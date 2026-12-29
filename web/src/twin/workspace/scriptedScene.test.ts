import { describe, expect, it } from "vitest"
import type { TwinSceneBundleJson } from "../api/types"
import { playbackMetaFixture, venueFixture } from "../api/twinFixtures"
import { workbenchBundleFixture } from "../workbench/workbenchFixtures"
import { buildTwinScene } from "../shared/twinScene"
import type { TwinScene } from "../shared/twinScene"
import { bodyKindOf } from "../viewport3d/bodies"
import { scriptedSceneOf } from "./scriptedScene"

type Table = Record<string, Record<string, unknown>>

const tableOf = (value: unknown): Table => value as Table

/** The scene a place opens on, as its script sets it out: what each node is, before any run is made of it. */
describe("the cast of a scene's script", () => {
  it("gives each node the role its profile gives it: a relay is a relay, drawn as the station it stands in for and not counted as a base station", () => {
    const bundle = workbenchBundleFixture()
    const profiles = tableOf(bundle.scenario["node_profiles"])
    const nodes = tableOf(bundle.scenario["nodes"])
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

/**
 * A scene as the shipped presets write one (`campus_walk`, `campus_binjiang`, and what the scene
 * assembler makes): each node's type is in the node's own `metadata`, and a profile says only what
 * its role, its mobility and its interfaces are.
 */
function campusBundle(nodes: Table): TwinSceneBundleJson {
  const bundle = workbenchBundleFixture()
  const profiles = tableOf(bundle.scenario["node_profiles"])
  return {
    ...bundle,
    scenario: {
      ...bundle.scenario,
      node_profiles: {
        ...profiles,
        "cw-terminal": { ...profiles["dog"], profile_id: "cw-terminal", role: "terminal" },
        "cw-station": { ...profiles["branch"], profile_id: "cw-station" },
      },
      nodes,
    },
  }
}

const node = (nodeId: string, profileId: string, metadata?: unknown): Record<string, unknown> => {
  const written: Record<string, unknown> = { node_id: nodeId, profile_id: profileId, subnet_ids: ["lab-air"], position_m: [3, 1, 0.5] }
  if (metadata !== undefined) {
    written["metadata"] = metadata
  }
  return written
}

describe("what kind of terminal a node of the script is", () => {
  it("is read from the node's own metadata, where the presets write it, so that the scene draws each node as what it is", () => {
    const cast = scriptedSceneOf(
      campusBundle({
        "cw-station": node("cw-station", "cw-station", { terminal_type: "base_station" }),
        "cw-core": node("cw-core", "cw-station", { terminal_type: "core_gateway" }),
        "walker-a": node("walker-a", "cw-terminal", { terminal_type: "pedestrian", route_id: "walk-1", speed_mps: "1.6" }),
        "car-1": node("car-1", "cw-terminal", { terminal_type: "vehicle" }),
        "desk-1": node("desk-1", "cw-terminal", { terminal_type: "fixed_terminal" }),
      }),
      venueFixture(),
    ).cast
    const typeOf = (nodeId: string): string | undefined => cast.find((entry) => entry.node_id === nodeId)?.terminal_type

    expect(typeOf("cw-station")).toBe("base_station")
    expect(typeOf("cw-core")).toBe("core_gateway")
    expect(typeOf("walker-a")).toBe("pedestrian")
    expect(typeOf("car-1")).toBe("vehicle")
    expect(typeOf("desk-1")).toBe("fixed_terminal")

    // The cast is drawn as a run's cast is: the station and the core are told apart by it, and the
    // movers are given figures of their own kind instead of the one box that stands for anything.
    const scene = buildTwinScene({ venue: venueFixture(), meta: { ...playbackMetaFixture(), nodes: cast }, frame: null, selectedNodeId: null })
    const shown = (nodeId: string): TwinScene["nodes"][number] => {
      const found = scene.nodes.find((entry) => entry.id === nodeId)
      if (found === undefined) {
        throw new Error(`no node ${nodeId}`)
      }
      return found
    }
    expect(shown("cw-station").kind).toBe("station")
    expect(shown("cw-core").kind).toBe("core")
    expect(bodyKindOf(shown("walker-a"))).toBe("pedestrian")
    expect(bodyKindOf(shown("car-1"))).toBe("vehicle")
    // A station stands as its mast, and is given no figure.
    expect(bodyKindOf(shown("cw-station"))).toBeNull()
  })

  it("keeps the type of a scene the workbench opens on, whose movers are robot dogs", () => {
    const cast = scriptedSceneOf(workbenchBundleFixture(), venueFixture()).cast

    expect(cast.find((entry) => entry.node_id === "dog-01")?.terminal_type).toBe("robot_dog")
    expect(cast.find((entry) => entry.node_id === "dog-02")?.terminal_type).toBe("robot_dog")
    expect(cast.filter((entry) => entry.role === "gateway").map((entry) => entry.terminal_type)).toEqual(["base_station", "base_station", "base_station"])
  })

  it("is empty for a node whose metadata says nothing, and nothing is thrown for a node that has none", () => {
    const cast = scriptedSceneOf(
      campusBundle({
        "bare-1": node("bare-1", "cw-terminal"),
        "empty-1": node("empty-1", "cw-terminal", {}),
        "other-1": node("other-1", "cw-terminal", { route_id: "walk-1" }),
        "typed-1": node("typed-1", "cw-terminal", { terminal_type: 7 }),
      }),
      venueFixture(),
    ).cast

    expect(cast.map((entry) => entry.terminal_type)).toEqual(["", "", "", ""])
  })

  it("passes over metadata that is not an object, whatever else it says", () => {
    const cast = scriptedSceneOf(
      campusBundle({
        "words-1": node("words-1", "cw-terminal", "pedestrian"),
        "none-1": node("none-1", "cw-terminal", null),
        "count-1": node("count-1", "cw-terminal", 12),
        "list-1": node("list-1", "cw-terminal", ["pedestrian"]),
      }),
      venueFixture(),
    ).cast

    expect(cast.map((entry) => entry.terminal_type)).toEqual(["", "", "", ""])
  })

  it("is taken from the profile only where the node's own metadata does not give it, as an older test scene wrote it", () => {
    const bundle = campusBundle({
      "old-1": node("old-1", "legacy-dog"),
      "new-1": node("new-1", "legacy-dog", { terminal_type: "pedestrian" }),
      "blank-1": node("blank-1", "legacy-dog", { terminal_type: 7 }),
    })
    const profiles = tableOf(bundle.scenario["node_profiles"])
    const legacy: TwinSceneBundleJson = {
      ...bundle,
      scenario: {
        ...bundle.scenario,
        node_profiles: { ...profiles, "legacy-dog": { ...profiles["dog"], profile_id: "legacy-dog", role: "terminal", metadata: { terminal_type: "robot_dog" } } },
      },
    }

    const cast = scriptedSceneOf(legacy, venueFixture()).cast

    expect(cast.find((entry) => entry.node_id === "old-1")?.terminal_type).toBe("robot_dog")
    // The node's own word stands where it has one.
    expect(cast.find((entry) => entry.node_id === "new-1")?.terminal_type).toBe("pedestrian")
    expect(cast.find((entry) => entry.node_id === "blank-1")?.terminal_type).toBe("robot_dog")
  })
})
