import { describe, expect, it } from "vitest"
import type { LiveEditPatchJson, TimelineActionJson } from "../api/types"
import { CABINET_ID, DOG, JAMMER_ID, LIVE_STATION, OTHER_STATION, PARTITION_ID, VIRTUAL_STATION } from "./workbenchFixtures"
import { workbenchBundleFixture, workbenchVenueFixture } from "./workbenchFixtures"
import {
  a3ParamsOf,
  applyPatches,
  jammerIsEmittingAt,
  nearestJammerOf,
  coalescePatches,
  coverageGridFor,
  draftBundle,
  estimateProbePatch,
  foldEdits,
  initialDraft,
  lockedViolation,
  prbInterfacesOf,
  stationInService,
  undoGroups,
} from "./liveEditModel"

const initial = () => initialDraft(workbenchBundleFixture(), workbenchVenueFixture())

const set = (
  target_kind: LiveEditPatchJson["target_kind"],
  target_id: string,
  field: string,
  value: unknown,
): LiveEditPatchJson => ({ target_kind, target_id, field, op: "set", value })

/** One live edit made at `atS`, numbered `id`. */
const live = (id: number, atS: number, ...patches: LiveEditPatchJson[]) => ({
  kind: "live" as const,
  id,
  label: `edit ${id}`,
  groups: [{ atS, patches }],
})

describe("what stands in the scene", () => {
  it("reads the stations, and which of them the Live Site owns", () => {
    const draft = initial()
    expect(draft.stationIds).toEqual([OTHER_STATION, VIRTUAL_STATION, LIVE_STATION])
    expect(draft.lockedNodeIds).toEqual([LIVE_STATION])
    expect(draft.lockedObstacleIds).toEqual([PARTITION_ID, "rru-pole"])
    expect(draft.terminalIds).toEqual([DOG, "dog-02"])
  })

  it("reads whether a station is in service at a moment, from the scene's own timeline", () => {
    const draft = initial()
    expect(stationInService(draft, VIRTUAL_STATION, 10)).toBe(true)
    expect(stationInService(draft, VIRTUAL_STATION, 25)).toBe(false)
    expect(stationInService(draft, VIRTUAL_STATION, 45)).toBe(true)
  })
})

describe("a live edit written into the scene", () => {
  it("switching a station is a timed action of the timeline from that moment on", () => {
    const applied = applyPatches(initial(), [set("node", VIRTUAL_STATION, "enabled", false)], 12, 1)
    expect(stationInService(applied.draft, VIRTUAL_STATION, 11)).toBe(true)
    expect(stationInService(applied.draft, VIRTUAL_STATION, 12)).toBe(false)
    // The scene's own timeline switches the station on again at 40 s, after the edit's moment.
    expect(stationInService(applied.draft, VIRTUAL_STATION, 39)).toBe(false)
    expect(stationInService(applied.draft, VIRTUAL_STATION, 45)).toBe(true)
    const added = applied.draft.timeline.at(-1)
    expect(added).toMatchObject({ action_id: "edit-1-rru-5", kind: "station_switch", at_s: 12, target_id: VIRTUAL_STATION, params: { on: false } })
    expect(applied.draft.timeline).toHaveLength(initial().timeline.length + 1)
  })

  it("changing one station's power leaves every other station sharing its profile as it was", () => {
    const applied = applyPatches(initial(), [set("radio_interface", `${VIRTUAL_STATION}/rf0`, "tx_power_dbm", 18)], 0, 2)
    const profiles = applied.draft.scenario.node_profiles
    expect(applied.draft.scenario.nodes[VIRTUAL_STATION]?.profile_id).toBe("branch#rru-5")
    expect(profiles["branch#rru-5"]?.interfaces[0]?.tx_power_dbm).toBe(18)
    expect(profiles["branch"]?.interfaces[0]?.tx_power_dbm).toBe(10)
    expect(applied.draft.scenario.nodes[LIVE_STATION]?.profile_id).toBe("branch")
  })

  it("points only an antenna that has a direction, and changes a flow's rate", () => {
    const plain = initial()
    const directional: typeof plain = {
      ...plain,
      scenario: {
        ...plain.scenario,
        node_profiles: {
          ...plain.scenario.node_profiles,
          branch: {
            ...plain.scenario.node_profiles["branch"]!,
            interfaces: plain.scenario.node_profiles["branch"]!.interfaces.map((item) => ({
              ...item,
              antenna: { ...item.antenna, type: "ant.directional.v1" },
            })),
          },
        },
      },
    }
    const pointing = applyPatches(directional, [set("radio_interface", `${OTHER_STATION}/rf0`, "pointing_az_deg", 90)], 0, 3)
    expect(pointing.draft.scenario.node_profiles["branch#rru-3"]?.interfaces[0]?.antenna.params["pointing_az_deg"]).toBe(90)
    const rate = applyPatches(initial(), [set("traffic_flow", "dog-02-video", "rate_pps", 40)], 0, 4)
    expect(rate.draft.scenario.traffic_flows["dog-02-video"]?.model.params["rate_pps"]).toBe(40)
    expect(rate.draft.scenario.traffic_flows["dog-01-video"]?.model.params["rate_pps"]).toBe(8)
  })

  it("moves a terminal", () => {
    const moved = applyPatches(initial(), [set("node", DOG, "position_m", [6, 3, 0.5])], 0, 5)
    expect(moved.draft.scenario.nodes[DOG]?.position_m).toEqual([6, 3, 0.5])
  })

  it("starts or stops a jammer as an interference action of the timeline", () => {
    const stopped = applyPatches(initial(), [set("jammer", JAMMER_ID, "enabled", false)], 20, 6)
    expect(stopped.draft.timeline.at(-1)).toMatchObject({ kind: "interference", at_s: 20, target_id: "jam-00", params: { jammer_id: JAMMER_ID, on: false } })
  })

  it("raises a body, moves it and changes what it costs a wave", () => {
    const raised = applyPatches(initial(), [set("obstacle", CABINET_ID, "height_m", 3)], 0, 7)
    expect(raised.draft.venue.obstacles.find((obstacle) => obstacle.obstacle_id === CABINET_ID)?.size_m[2]).toBe(3)
    const moved = applyPatches(raised.draft, [set("obstacle", CABINET_ID, "position_m", [6, 5.5, 1])], 0, 8)
    const thickened = applyPatches(moved.draft, [set("obstacle", CABINET_ID, "attenuation_db", 30)], 0, 9)
    const cabinet = thickened.draft.venue.obstacles.find((obstacle) => obstacle.obstacle_id === CABINET_ID)
    expect(cabinet).toMatchObject({ position_m: [6, 5.5, 1], attenuation_db: 30, size_m: [4, 0.8, 3] })
  })

  it("adds a body and takes one away", () => {
    const wall = {
      obstacle_id: "wall-new",
      name: "新隔墙",
      shape: "box" as const,
      position_m: [10, 3, 1] as const,
      size_m: [0.2, 4, 2] as const,
      rotation_deg: [0, 0, 0] as const,
      footprint_m: null,
      material: "concrete",
      attenuation_db: 10,
      editable: true,
      site_locked: false,
    }
    const added = applyPatches(initial(), [{ target_kind: "obstacle", target_id: "wall-new", field: "", op: "add", value: wall }], 0, 10)
    expect(added.draft.venue.obstacles.map((obstacle) => obstacle.obstacle_id)).toContain("wall-new")
    const removed = applyPatches(added.draft, [{ target_kind: "obstacle", target_id: "wall-new", field: "", op: "remove", value: null }], 0, 11)
    expect(removed.draft.venue.obstacles.map((obstacle) => obstacle.obstacle_id)).not.toContain("wall-new")
  })

  it("redraws a route: its corners, whether it closes, and how fast it is walked", () => {
    const draft = initial()
    const corners = [...(draft.venue.routes[0]?.waypoints_m ?? []), [12, 5, 0]]
    const redrawn = applyPatches(draft, [set("route", "dog-01-patrol", "waypoints_m", corners)], 0, 12)
    expect(redrawn.draft.venue.routes[0]?.waypoints_m).toHaveLength(5)
    const opened = applyPatches(redrawn.draft, [set("route", "dog-01-patrol", "closed_loop", false)], 0, 13)
    const faster = applyPatches(opened.draft, [set("route", "dog-01-patrol", "default_speed_mps", 1.5)], 0, 14)
    expect(faster.draft.venue.routes[0]).toMatchObject({ closed_loop: false, default_speed_mps: 1.5 })
  })
})

describe("an action of the script that carries no parameters", () => {
  it("reads as a switch that changes nothing, and never throws", () => {
    const bare = { action_id: "bare", kind: "station_switch", at_s: 1, target_id: VIRTUAL_STATION } as unknown as TimelineActionJson
    const withBare = initialDraft(workbenchBundleFixture({ timeline_actions: [bare] }), workbenchVenueFixture())
    expect(() => stationInService(withBare, VIRTUAL_STATION, 2)).not.toThrow()
    expect(stationInService(withBare, VIRTUAL_STATION, 2)).toBe(true)
    expect(() => jammerIsEmittingAt(withBare, JAMMER_ID, 20)).not.toThrow()
    expect(jammerIsEmittingAt(withBare, JAMMER_ID, 20)).toBe(true)
    const folded = foldEdits(withBare, [
      { kind: "timeline", id: 1, label: "bare", action: { ...bare, kind: "interference", target_id: "jam-00" } as unknown as TimelineActionJson },
    ])
    expect(folded.draft.scenario.jammers[JAMMER_ID]).toMatchObject({ start_s: 15, stop_s: 30 })
  })
})

describe("a jammer", () => {
  it("emits only inside the window the scenario gives it, whatever the timeline says", () => {
    const draft = initial()
    expect(jammerIsEmittingAt(draft, JAMMER_ID, 0)).toBe(false)
    expect(jammerIsEmittingAt(draft, JAMMER_ID, 14.9)).toBe(false)
    expect(jammerIsEmittingAt(draft, JAMMER_ID, 15)).toBe(true)
    expect(jammerIsEmittingAt(draft, JAMMER_ID, 29.9)).toBe(true)
    expect(jammerIsEmittingAt(draft, JAMMER_ID, 30)).toBe(false)
    expect(jammerIsEmittingAt(draft, "no-such-jammer", 20)).toBe(false)
  })

  it("is switched off by a timed action inside its window, and switched on again", () => {
    const off = applyPatches(initial(), [set("jammer", JAMMER_ID, "enabled", false)], 20, 1)
    expect(jammerIsEmittingAt(off.draft, JAMMER_ID, 20)).toBe(false)
    expect(jammerIsEmittingAt(off.draft, JAMMER_ID, 16)).toBe(true)
    expect(off.inverses).toEqual([set("jammer", JAMMER_ID, "enabled", true)])
    const on = applyPatches(off.draft, [set("jammer", JAMMER_ID, "enabled", true)], 22, 2)
    expect(jammerIsEmittingAt(on.draft, JAMMER_ID, 22)).toBe(true)
    expect(jammerIsEmittingAt(on.draft, JAMMER_ID, 21)).toBe(false)
  })
})

describe("what may not be changed", () => {
  it("names the station of the Live Site an edit would change, and the obstacle it would change", () => {
    const draft = initial()
    expect(lockedViolation(draft, [set("node", VIRTUAL_STATION, "enabled", false)])).toBeNull()
    expect(lockedViolation(draft, [set("node", LIVE_STATION, "enabled", false)])).toBe(LIVE_STATION)
    expect(lockedViolation(draft, [set("radio_interface", `${LIVE_STATION}/rf0`, "tx_power_dbm", 20)])).toBe(LIVE_STATION)
    expect(lockedViolation(draft, [set("obstacle", PARTITION_ID, "attenuation_db", 3)])).toBe(PARTITION_ID)
    expect(lockedViolation(draft, [{ target_kind: "obstacle", target_id: PARTITION_ID, field: "", op: "remove", value: null }])).toBe(PARTITION_ID)
    expect(lockedViolation(draft, [set("obstacle", CABINET_ID, "attenuation_db", 3)])).toBeNull()
  })
})

describe("what undoes an edit", () => {
  /** The scenario as each node lives it. An edit gives a node a profile of its own, so profiles are read through the nodes that mount them. */
  function resolved(draft: ReturnType<typeof initial>): unknown {
    return Object.fromEntries(
      Object.entries(draft.scenario.nodes).map(([nodeId, node]) => {
        const profile = draft.scenario.node_profiles[node.profile_id]
        return [nodeId, { position_m: node.position_m, role: profile?.role, mobility: profile?.mobility, interfaces: profile?.interfaces }]
      }),
    )
  }

  const check = (patches: LiveEditPatchJson[], atS: number): void => {
    const before = initial()
    const applied = applyPatches(before, patches, atS, 1)
    const undone = applyPatches(applied.draft, applied.inverses, atS, 2)
    // Everything but the timeline is as it was; the timeline keeps the action and its opposite.
    expect(resolved(undone.draft)).toEqual(resolved(before))
    expect(undone.draft.scenario.traffic_flows).toEqual(before.scenario.traffic_flows)
    expect(undone.draft.venue).toEqual(before.venue)
    // Each switch, the edit's and its opposite, is one more timed action of the timeline.
    const switches = (patches: readonly LiveEditPatchJson[]): number =>
      patches.filter((patch) => (patch.target_kind === "node" || patch.target_kind === "jammer") && patch.field === "enabled").length
    expect(undone.draft.timeline.length).toBe(applied.draft.timeline.length + switches(applied.inverses))
  }

  it("the opposite of a switch, a parameter, a body and a route", () => {
    check([set("node", VIRTUAL_STATION, "enabled", false)], 12)
    check([set("radio_interface", `${OTHER_STATION}/rf0`, "tx_power_dbm", 18)], 0)
    check([set("traffic_flow", "dog-01-video", "rate_pps", 50)], 0)
    check([set("node", DOG, "position_m", [9, 9, 0.5])], 0)
    check([set("obstacle", CABINET_ID, "attenuation_db", 3)], 0)
    check([set("obstacle", CABINET_ID, "height_m", 1)], 0)
    check([set("route", "dog-01-patrol", "closed_loop", false)], 0)
  })

  it("a switch is undone by the state the station had at that moment, not by blind toggling", () => {
    // At 25 s the scene's own timeline has already switched the station off: switching it on is no change to undo.
    const applied = applyPatches(initial(), [set("node", VIRTUAL_STATION, "enabled", true)], 25, 1)
    expect(applied.inverses).toEqual([set("node", VIRTUAL_STATION, "enabled", false)])
  })

  it("keeps one patch for each thing an edit changes, the last of them", () => {
    const coalesced = coalescePatches([set("node", OTHER_STATION, "enabled", false), set("node", OTHER_STATION, "enabled", true)])
    expect(coalesced).toEqual([set("node", OTHER_STATION, "enabled", true)])
  })
})

describe("the edits of a session, folded over its scene", () => {
  it("applies the edits in order and tells what undoes the last of them", () => {
    const folded = foldEdits(initial(), [live(1, 0, set("radio_interface", `${OTHER_STATION}/rf0`, "tx_power_dbm", 18)), live(2, 5, set("node", VIRTUAL_STATION, "enabled", false))])
    expect(folded.draft.scenario.node_profiles["branch#rru-3"]?.interfaces[0]?.tx_power_dbm).toBe(18)
    expect(stationInService(folded.draft, VIRTUAL_STATION, 6)).toBe(false)
    const groups = undoGroups(folded.steps)
    expect(groups).toHaveLength(2)
    expect(groups[0]?.patches).toEqual([set("node", VIRTUAL_STATION, "enabled", true)])
    expect(groups[1]?.patches).toEqual([set("radio_interface", `${OTHER_STATION}/rf0`, "tx_power_dbm", 10)])
  })

  it("undoes two edits of one thing with the value the first of them found", () => {
    const folded = foldEdits(initial(), [
      live(1, 0, set("obstacle", CABINET_ID, "attenuation_db", 15)),
      live(2, 0, set("obstacle", CABINET_ID, "attenuation_db", 30)),
    ])
    // Both were made at one moment, so one patch undoes both: the attenuation before the first.
    expect(undoGroups(folded.steps)).toEqual([{ atS: 0, patches: [set("obstacle", CABINET_ID, "attenuation_db", 12)] }])
  })

  it("undoes edits made at different moments in the order that leaves the scene as it was", () => {
    const folded = foldEdits(initial(), [
      live(1, 3, set("node", OTHER_STATION, "enabled", false)),
      live(2, 9, set("node", OTHER_STATION, "enabled", true)),
      live(3, 9, set("radio_interface", `${OTHER_STATION}/rf0`, "tx_power_dbm", 20)),
    ])
    const groups = undoGroups(folded.steps)
    expect(groups.map((group) => group.atS)).toEqual([9, 3])
    expect(groups[0]?.patches).toEqual([
      set("radio_interface", `${OTHER_STATION}/rf0`, "tx_power_dbm", 10),
      set("node", OTHER_STATION, "enabled", false),
    ])
    expect(groups[1]?.patches).toEqual([set("node", OTHER_STATION, "enabled", true)])
  })

  it("carries a timed action of the scene and a change to the scenario itself, which only a new scene undoes", () => {
    const move: TimelineActionJson = { action_id: "plan-1", kind: "move", at_s: 12, target_id: DOG, params: { route_id: "dog-01-patrol" } }
    const folded = foldEdits(initial(), [
      { kind: "timeline", id: 1, label: "move", action: move },
      { kind: "scenario", id: 2, label: "A3", change: { type: "a3_params", params: { hysteresis_db: 6, time_to_trigger_s: 2 } } },
    ])
    expect(folded.draft.timeline.at(-1)).toEqual(move)
    expect(a3ParamsOf(folded.draft)).toMatchObject({ hysteresis_db: 6, time_to_trigger_s: 2 })
    expect(undoGroups(folded.steps)).toEqual([])
  })

  it("enables PRB scheduling on the stations and then reads the scheduler each interface runs", () => {
    expect(prbInterfacesOf(initial())).toEqual([])
    const folded = foldEdits(initial(), [{ kind: "scenario", id: 1, label: "PRB", change: { type: "enable_prb", scheduler: "rr" } }])
    // The two stations a person may change are given the scheduler, each on a profile of its own; the site's keeps its stack.
    expect(prbInterfacesOf(folded.draft).map((item) => item.scheduler)).toEqual(["rr", "rr"])
    expect(prbInterfacesOf(folded.draft).map((item) => item.nodeId)).toEqual([OTHER_STATION, VIRTUAL_STATION])
    expect(folded.draft.scenario.node_profiles["branch#rru-5"]?.interfaces[0]?.protocol_stack.type).toBe("mac.prb_ofdma.v1")
    expect(folded.draft.scenario.node_profiles["branch"]?.interfaces[0]?.protocol_stack.type).toBe("mac.tdma.v1")
  })
})

describe("the scene as it is handed back to the gateway", () => {
  it("names the venue version it is made in, and carries the edits and the timeline", () => {
    const folded = foldEdits(initial(), [live(1, 6, set("node", VIRTUAL_STATION, "enabled", false))])
    const bundle = draftBundle(folded.draft, { bundleId: "lab-workbench", name: "实验室：工作台", description: "" }, {
      venue_id: "lab-studio--copy",
      version: "1.0.1",
      sha256: "c".repeat(64),
    })
    expect(bundle.venue.venue_id).toBe("lab-studio--copy")
    expect(bundle.timeline_actions.map((action) => action.action_id)).toEqual(["off-1", "on-1", "edit-1-rru-5"])
    expect(bundle.binding_map.raw_to_node_id).toEqual({ "DOG-01": DOG })
  })
})

describe("what the workbench asks of a scene", () => {
  it("picks a grid whose points the gateway will compute, finer where the place is small", () => {
    const small = coverageGridFor(workbenchVenueFixture(), {})
    expect(small.bounds_m).toEqual([0, 40, 0, 24])
    const cells = (Math.floor(40 / small.step_m) + 1) * (Math.floor(24 / small.step_m) + 1)
    expect(cells).toBeLessThanOrEqual(4096)
    expect(small.height_m).toBe(1.5)
    const campus = coverageGridFor(workbenchVenueFixture({ bounds_m: [0, 900, 0, 600, 0, 30] }), {})
    expect((Math.floor(900 / campus.step_m) + 1) * (Math.floor(600 / campus.step_m) + 1)).toBeLessThanOrEqual(4096)
  })

  it("names no tracer in the grid until a person chooses one, so that the host's own default traces the field", () => {
    // The gateway traces a grid that names no tracer with the best one the host has — Sionna RT
    // where it is installed, the built-in ray caster elsewhere (ADR-0016). A grid that named the
    // built-in caster would keep that default from ever applying.
    const unchosen = coverageGridFor(workbenchVenueFixture(), {})
    expect("method" in unchosen).toBe(false)
    expect(coverageGridFor(workbenchVenueFixture(), { method: "sionna_rt" }).method).toBe("sionna_rt")
    expect(coverageGridFor(workbenchVenueFixture(), { method: "builtin_ray_caster" }).method).toBe("builtin_ray_caster")
  })

  it("finds an edit that changes nothing, for asking an estimate of a scene as it stands", () => {
    const probe = estimateProbePatch(initial(), 25)
    expect(probe).toEqual(set("node", OTHER_STATION, "enabled", true))
  })

  it("asks that estimate of a station a person may change, never of one the Live Site owns", () => {
    const lockedFirst = initialDraft(workbenchBundleFixture(), workbenchVenueFixture({ site_boundary: { ...workbenchVenueFixture().site_boundary, locked_node_ids: [OTHER_STATION] } }))
    // The station is off at 25 s by the scene's own timeline, so the edit that changes nothing keeps it off.
    expect(estimateProbePatch(lockedFirst, 25)).toEqual(set("node", VIRTUAL_STATION, "enabled", false))
    expect(estimateProbePatch(lockedFirst, 10)).toEqual(set("node", VIRTUAL_STATION, "enabled", true))
    const allLocked = initialDraft(workbenchBundleFixture(), workbenchVenueFixture({ site_boundary: { ...workbenchVenueFixture().site_boundary, locked_node_ids: [LIVE_STATION, OTHER_STATION, VIRTUAL_STATION] } }))
    expect(estimateProbePatch(allLocked, 25)).toBeNull()
  })
})

describe("a jammer switched by the scene's script", () => {
  const scripted = (atS: number, on = true): Parameters<typeof foldEdits>[1][number] => ({
    kind: "timeline",
    id: 1,
    label: "interference",
    action: { action_id: "plan-1", kind: "interference", at_s: atS, target_id: "jam-00", params: { jammer_id: JAMMER_ID, on } },
  })

  it("is set to emit from the action's moment, for as long as it emitted before, when the moment lies before its window", () => {
    const before = initial().scenario.jammers[JAMMER_ID]
    expect(before).toMatchObject({ start_s: 15, stop_s: 30 })
    const moved = foldEdits(initial(), [scripted(10)]).draft.scenario.jammers[JAMMER_ID]
    expect(moved).toMatchObject({ start_s: 10, stop_s: 25 })
    expect(jammerIsEmittingAt(foldEdits(initial(), [scripted(10)]).draft, JAMMER_ID, 12)).toBe(true)
  })

  it("keeps its window when the action lies inside it, or switches the jammer off", () => {
    expect(foldEdits(initial(), [scripted(20)]).draft.scenario.jammers[JAMMER_ID]).toMatchObject({ start_s: 15, stop_s: 30 })
    expect(foldEdits(initial(), [scripted(40, false)]).draft.scenario.jammers[JAMMER_ID]).toMatchObject({ start_s: 15, stop_s: 30 })
    // An action after the window closed moves the window to begin there.
    expect(foldEdits(initial(), [scripted(40)]).draft.scenario.jammers[JAMMER_ID]).toMatchObject({ start_s: 40, stop_s: 55 })
  })

  it("is found by its distance to a point of the place", () => {
    expect(nearestJammerOf(initial(), [14, 3])).toBe(JAMMER_ID)
    expect(nearestJammerOf(initial(), [0, 0])).toBe(JAMMER_ID)
    const none = initialDraft(workbenchBundleFixture(), workbenchVenueFixture())
    expect(nearestJammerOf({ ...none, scenario: { ...none.scenario, jammers: {} } }, [0, 0])).toBeNull()
  })
})
