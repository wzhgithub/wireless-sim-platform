import { describe, expect, it } from "vitest"
import { CAMERA_PRESETS } from "../shared/cameraPresets"
import { playbackOptionsFromSearch } from "../playback/usePlaybackController"
import { MOST_FOLLOWED_NODE_ID_CHARS, WORKSPACE_PANELS, workspaceAddressOf } from "./workspaceAddress"

/** What the workspace's own address names, read from its query string. */
const addressOf = (search: string): ReturnType<typeof workspaceAddressOf> => workspaceAddressOf("/twin", new URLSearchParams(search))

describe("what the address of the workspace names", () => {
  it("names the part, the run, the scene and the place, and nothing of how the scene is shown, where it says nothing of them", () => {
    expect(addressOf("")).toEqual({
      part: "overview",
      runId: null,
      bundleId: null,
      venueId: null,
      preset: undefined,
      followNodeId: null,
      panel: "open",
      pip: undefined,
      autoplay: undefined,
      loop: undefined,
    })
  })

  it("still names a playback's run and a workbench's scene, as the links written before do", () => {
    const run = workspaceAddressOf("/twin/playback", new URLSearchParams("run_id=run-7&autoplay=0"))
    expect(run.part).toBe("playback")
    expect(run.runId).toBe("run-7")
    expect(run.autoplay).toBe(false)
    const scene = workspaceAddressOf("/twin/workbench", new URLSearchParams("bundle_id=scene-1&venue=lab-studio"))
    expect(scene.part).toBe("workbench")
    expect(scene.bundleId).toBe("scene-1")
    expect(scene.venueId).toBe("lab-studio")
  })
})

describe("the view the address asks for", () => {
  it("is one of the named views a viewport offers, by its name", () => {
    const names = CAMERA_PRESETS.map((preset) => preset.id)
    expect(names).toEqual(["overview", "street", "riverside", "top-down", "follow", "corner"])
    for (const name of names) {
      expect(addressOf(`preset=${name}`).preset).toBe(name)
    }
    // The name is read as it is written, with no more around it than spaces.
    expect(addressOf("preset=%20follow%20").preset).toBe("follow")
  })

  it("is none where the address names a view the console does not have, or names one as nothing", () => {
    for (const search of ["preset=bogus", "preset=Follow", "preset=", "preset=%20", "preset=focus", "preset[0]=follow"]) {
      expect(addressOf(search).preset, search).toBeUndefined()
    }
  })
})

describe("the terminal the address asks the views to follow", () => {
  it("is read by its id, as a link carries it", () => {
    expect(addressOf("follow_node_id=ped-1").followNodeId).toBe("ped-1")
    expect(addressOf("follow_node_id=%20ue-007%20").followNodeId).toBe("ue-007")
    // A name of the most characters a link may carry is carried whole.
    const longest = "n".repeat(MOST_FOLLOWED_NODE_ID_CHARS)
    expect(addressOf(`follow_node_id=${longest}`).followNodeId).toBe(longest)
  })

  it("is none where the id says nothing, is too long for a link, or holds a control character", () => {
    expect(MOST_FOLLOWED_NODE_ID_CHARS).toBe(128)
    for (const search of ["follow_node_id=", "follow_node_id=%20", "follow_node_id=%20%20"]) {
      expect(addressOf(search).followNodeId, search).toBeNull()
    }
    // Only the name is ignored: the rest of the address is read as it was.
    const tooLong = addressOf(`follow_node_id=${"n".repeat(MOST_FOLLOWED_NODE_ID_CHARS + 1)}&preset=top-down`)
    expect(tooLong.followNodeId).toBeNull()
    expect(tooLong.preset).toBe("top-down")
    // The null character, a line break, the tab, the delete character and the next-line character.
    for (const search of ["follow_node_id=%00", "follow_node_id=ped-1%00", "follow_node_id=ue%0D%0AX-Injected%3A1", "follow_node_id=ue%09", "follow_node_id=ue%7F", "follow_node_id=ue%C2%85"]) {
      expect(addressOf(search).followNodeId, search).toBeNull()
    }
  })
})

describe("the dock the address asks for beside the scene", () => {
  it("is one of the five names the console gives its panels", () => {
    expect([...WORKSPACE_PANELS]).toEqual(["open", "collapsed", "monitor", "edit", "analysis"])
    for (const panel of WORKSPACE_PANELS) {
      expect(addressOf(`panel=${panel}`).panel).toBe(panel)
    }
  })

  it("is the dock as it stands, where the address names a panel the console does not have", () => {
    for (const search of ["panel=nope", "panel=Collapse", "panel=", "panel%5B%5D=monitor"]) {
      expect(addressOf(search).panel, search).toBe("open")
    }
  })
})

describe("whether the address asks for the small view", () => {
  it.each(["1", "true", "on", "yes", "TRUE", "Yes", ""])("is yes, written as pip=%s", (value) => {
    expect(addressOf(`pip=${value}`).pip).toBe(true)
  })

  it("is yes where the address names the small view and nothing else, as a link may", () => {
    expect(addressOf("pip").pip).toBe(true)
    expect(addressOf("preset=overview&pip").pip).toBe(true)
  })

  it.each(["0", "false", "off", "no", "FALSE", "Off"])("is no, written as %s", (value) => {
    expect(addressOf(`pip=${value}`).pip).toBe(false)
  })

  it("is not said where the address says it another way", () => {
    for (const search of ["", "pip=maybe", "pip=2", "pip=on%20off", "pip%5B%5D=1", "pip%5B%5D=0"]) {
      expect(addressOf(search).pip, search).toBeUndefined()
    }
  })
})

describe("whether the address asks a playback to play and to start again", () => {
  it.each(["", "=1", "=0", "=true", "=false", "=on", "=off", "=yes", "=no", "=maybe", "=TRUE"])("agrees, written as %s, with the reading the playback gives the address itself", (value) => {
    const own = playbackOptionsFromSearch(`autoplay${value}&loop${value}`)
    const address = addressOf(`autoplay${value}&loop${value}`)
    expect(address.autoplay).toBe(own.autoplay)
    expect(address.loop).toBe(own.loop)
  })

  it("reads a yes and a no as the link that opens a viewport writes them", () => {
    const address = addressOf("autoplay=0&loop=1&pip=1")
    expect(address.autoplay).toBe(false)
    expect(address.loop).toBe(true)
    expect(address.pip).toBe(true)
  })
})

describe("an address that says everything at once", () => {
  it("is read whole, and what it says wrongly is left out without a word thrown", () => {
    const address = addressOf("venue=campus-walk&preset=follow&follow_node_id=ped-1&pip=0&panel=collapsed&autoplay=1&loop=0")
    expect(address).toMatchObject({ venueId: "campus-walk", preset: "follow", followNodeId: "ped-1", pip: false, panel: "collapsed", autoplay: true, loop: false })

    expect(() => addressOf("preset=bogus&panel=nope&follow_node_id=%00")).not.toThrow()
    expect(addressOf("preset=bogus&panel=nope&follow_node_id=%00")).toMatchObject({ preset: undefined, panel: "open", followNodeId: null })
  })
})
