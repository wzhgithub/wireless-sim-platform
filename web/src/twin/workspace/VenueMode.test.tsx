import { StrictMode } from "react"
import type { ReactElement } from "react"
import { act, configure, fireEvent, render, screen, waitFor, within } from "@testing-library/react"
import { MemoryRouter } from "react-router-dom"
import { afterEach, describe, expect, it, vi } from "vitest"
import { SessionProvider } from "../../session/SessionContext"
import { FakeGateway } from "../../testing/fakeGateway"
import { motionPreferred } from "../playback/playbackFixtures"
import { SCRIPT_PREVIEW_LABEL } from "../shared/scriptPreviewMotion"
import { SHIPPED_VENUES } from "../architecture/shippedVenues"
import { workbenchVenueFixture } from "../workbench/workbenchFixtures"
import { TwinWorkspace } from "./TwinWorkspace"
import { schedulersAskedOf, serveWalkingCampus, sessionsAskedOf, stubWebGL, venueResponseOf, venueSummaryOf } from "./workspaceFixtures"
import { WALK_FIXED, WALK_PEDESTRIAN, WALK_STATION, walkBundleFixture, walkVenueFixture } from "./workspaceFixtures"

/**
 * The opening view of the Twin Workspace at its own address, as the record's Q1 to Q3, Q5, Q8 and Q9
 * settled it: the place it opens on and the places its bar offers; what the address asks of the
 * scene; the preview of a scene's script before any run of it, and the one run the workspace asks
 * the engine for by itself; and the monitor beside the scene, which shows what the scene and the run
 * have to show and never what their place would suggest.
 */

/** How the page under test polls the job of a default run: as fast as a test has time for. */
const POLL_MS = 2

// The page asks the gateway for its place, its scene, a session, a run and a job before a run is on
// screen, and other files test beside this one on a shared machine: each lookup waits longer than the
// second a lookup usually has, and a test longer than the five seconds it usually has.
configure({ asyncUtilTimeout: 8000 })
vi.setConfig({ testTimeout: 30000 })

/** The workspace at `path`, as the console mounts it: a router and a session around it. */
function mountWorkspace(gateway: FakeGateway, path = "/twin", strict = false): ReturnType<typeof render> {
  const page: ReactElement = strict ? (
    <StrictMode>
      <TwinWorkspace pollMs={POLL_MS} />
    </StrictMode>
  ) : (
    <TwinWorkspace pollMs={POLL_MS} />
  )
  return render(
    <MemoryRouter initialEntries={[path]}>
      <SessionProvider fetch={gateway.fetch}>{page}</SessionProvider>
    </MemoryRouter>,
  )
}

/** What the place is chosen in: the bar's own list. */
const placeList = (): HTMLSelectElement => screen.getByRole("combobox", { name: "场所" }) as HTMLSelectElement

/** The line under the bar that says what the scene on screen simplifies. */
const simplificationLine = (): string => document.querySelector(".twin-workspace-simplification")?.textContent ?? ""

/** Whether a number of the radio is written in a node of the page: a power, a quality, a rate or a share. */
const RADIO_NUMBER = /-?\d+(?:\.\d+)?\s*(?:dBm|dB|Mbit\/s|%)/

/** What one of the monitor's rate cards reads, by its name. */
const rateOf = (name: string): string => {
  const card = screen.getByText(name).closest(".twin-monitor-rate")
  if (card === null) {
    throw new Error(`no rate card named ${name}`)
  }
  return card.querySelector(".value")?.textContent ?? ""
}

/** Where a node is drawn on the plan, in the metres of its place. */
const placeOf = (nodeId: string): { readonly x: number; readonly y: number } => {
  const glyph = document.querySelector(`[data-layer="nodes"] [data-node-id="${nodeId}"]`)
  const shape = glyph?.querySelector("circle, rect, path")
  if (glyph === null || shape === null || shape === undefined) {
    throw new Error(`no node ${nodeId} is drawn on the plan`)
  }
  const x = Number(shape.getAttribute("cx") ?? shape.getAttribute("x"))
  const y = Number(shape.getAttribute("cy") ?? shape.getAttribute("y"))
  return { x, y }
}

/** The view that fills the viewport, by what it says it shows. */
const mainView = (): { readonly view: string | null; readonly followed: string | null } => {
  const found = document.querySelector<HTMLElement>('[data-viewport-role="main"][data-view]')
  return { view: found?.getAttribute("data-view") ?? null, followed: found?.getAttribute("data-followed-node") ?? null }
}

/** Waits until the place is drawn as a plan, and gives the plan. */
const drawnPlan = (): Promise<HTMLElement> => screen.findByRole("application", { name: "场所平面图" })

/** How many requests the console sent for the playback of one run. */
const requestsForRun = (gateway: FakeGateway, runId: string): number => gateway.requests.filter((request) => request.path.includes(`/runs/${runId}/`)).length

/** Lets what has been asked of the gateway be answered. */
const settle = async (): Promise<void> => {
  await act(async () => {
    await new Promise<void>((resolve) => {
      setTimeout(resolve, 20)
    })
  })
}

let restoreBrowser: () => void = () => undefined

afterEach(() => {
  restoreBrowser()
  restoreBrowser = () => undefined
  vi.useRealTimers()
  motionPreferred(false)
  vi.unstubAllGlobals()
})

describe("the place the workspace opens on", () => {
  it("is the walking campus, where the address names no place", async () => {
    mountWorkspace(new FakeGateway())

    await waitFor(() => expect(placeList().value).toBe("campus-walk"))
    expect(within(placeList()).getByRole("option", { name: "步行园区" })).toBeDefined()
    expect(simplificationLine()).toContain("步行园区")
  })

  it("is offered in the bar with the Binjiang park and the places of the signed-in user's own, and with none other of the platform's", async () => {
    const gateway = new FakeGateway()
    const rooftop = walkVenueFixture({ venue_id: "my-rooftop", name: "我的楼顶" })
    gateway.answer("GET", "/api/v1/twin/venues", () => ({
      status: 200,
      body: { venues: [...SHIPPED_VENUES.map((venue) => venueSummaryOf(walkVenueFixture({ venue_id: venue.venueId, name: venue.name, kind: venue.kind }))), venueSummaryOf(rooftop, "usr-researcher")] },
    }))
    mountWorkspace(gateway)

    await waitFor(() => expect(placeList().options.length).toBe(3))
    expect(Array.from(placeList().options).map((option) => option.getAttribute("value"))).toEqual(["campus-walk", "campus-binjiang", "my-rooftop"])
    // The platform's other places are still shipped, each with its way into its workbench.
    expect(SHIPPED_VENUES.map((venue) => venue.venueId)).toEqual(["campus-binjiang", "lab-studio", "campus-small", "campus-walk", "factory-demo", "high-speed-hetero"])
  })

  it("is another of the platform's places where the address names it, and the bar shows it by its name", async () => {
    const gateway = new FakeGateway()
    const laboratory = workbenchVenueFixture({ venue_id: "lab-studio", name: "实验室" })
    gateway.answer("GET", "/api/v1/twin/venues", () => ({ status: 200, body: { venues: [venueSummaryOf(laboratory)] } }))
    gateway.answer("GET", "/api/v1/twin/venues/lab-studio/versions/1.0.0", () => ({ status: 200, body: venueResponseOf(laboratory) }))
    mountWorkspace(gateway, "/twin?venue=lab-studio")

    await waitFor(() => expect(placeList().value).toBe("lab-studio"))
    expect(within(placeList()).getByRole("option", { name: "实验室" })).toBeDefined()
    await waitFor(() => expect(simplificationLine()).toContain("实验室"))
    expect(simplificationLine()).not.toContain("步行园区")
  })
})

describe("how the address asks the scene to be shown", () => {
  beforeEach(() => {
    restoreBrowser = stubWebGL()
  })

  it("takes the view and the terminal the address names, keeps the small view closed where the address says so, and holds the dock closed", async () => {
    const gateway = new FakeGateway()
    serveWalkingCampus(gateway)
    mountWorkspace(gateway, "/twin?preset=follow&follow_node_id=pedestrian-a&pip=0&panel=collapsed")

    await waitFor(() => expect(mainView()).toEqual({ view: "follow", followed: WALK_PEDESTRIAN }))
    expect(document.querySelector('[data-viewport-role="inset"]')).toBeNull()
    expect(screen.queryByRole("complementary", { name: "数字孪生工作区面板" })).toBeNull()
    expect(screen.getByRole("button", { name: "展开面板" })).toBeDefined()
  })

  it("leaves the scene as the page would have it where the address names things the console does not have, and throws nothing", async () => {
    const gateway = new FakeGateway()
    serveWalkingCampus(gateway)
    expect(() => mountWorkspace(gateway, "/twin?preset=bogus&panel=nope&follow_node_id=%00")).not.toThrow()

    await waitFor(() => expect(mainView().view).toBe("overview"))
    // No terminal being named, the small view follows the scene's own walker.
    await waitFor(() => expect(document.querySelector('[data-viewport-role="inset"]')?.getAttribute("data-followed-node")).toBe(WALK_PEDESTRIAN))
    expect(screen.getByRole("complementary", { name: "数字孪生工作区面板" })).toBeDefined()
    expect(screen.getByRole("tab", { name: "监测" }).getAttribute("aria-selected")).toBe("true")
  })

  it("shows the small view from the start in three dimensions, following the walker of the scene, where the address says nothing of it", async () => {
    const gateway = new FakeGateway()
    serveWalkingCampus(gateway)
    mountWorkspace(gateway)

    await waitFor(() => expect(document.querySelector('[data-viewport-role="inset"]')?.getAttribute("data-followed-node")).toBe(WALK_PEDESTRIAN))
  })

  it.each([
    ["monitor", "监测"],
    ["edit", "实验"],
    ["analysis", "数据"],
  ])("opens the dock on its page %s where the address asks for the panel %s", async (panel, page) => {
    const gateway = new FakeGateway()
    serveWalkingCampus(gateway)
    mountWorkspace(gateway, `/twin?panel=${panel}`)

    expect((await screen.findByRole("tab", { name: new RegExp(`^${page}`) })).getAttribute("aria-selected")).toBe("true")
  })
})

describe("the opening view before any run of the scene", () => {
  it("shows the scene as the preview of its script while the engine computes a run of it, and writes no number of the radio", async () => {
    const gateway = new FakeGateway()
    serveWalkingCampus(gateway, { job: "running" })
    const { container } = mountWorkspace(gateway)

    // The scene is drawn from what the script says: the station, the walker and the terminal that stands still.
    await drawnPlan()
    for (const nodeId of [WALK_STATION, WALK_PEDESTRIAN, WALK_FIXED]) {
      expect(document.querySelector(`[data-node-id="${nodeId}"]`), nodeId).not.toBeNull()
    }
    // Over the scene, on a pill of glass, it says what is on screen.
    const pill = (await screen.findAllByText(SCRIPT_PREVIEW_LABEL)).find((element) => element.closest(".twin-float-notice") !== null)
    expect(pill, "the notice over the scene").toBeDefined()
    expect(screen.getByRole("region", { name: "场景" }).contains(pill ?? null)).toBe(true)

    // The monitor leads with the two rates, and reads a dash for each: nothing of the radio is on the page.
    const dock = screen.getByRole("region", { name: "监测" })
    expect(rateOf("上行吞吐量")).toBe("—")
    expect(rateOf("下行吞吐量")).toBe("—")
    expect(dock.textContent ?? "").not.toMatch(RADIO_NUMBER)
    expect(container.textContent ?? "").not.toMatch(RADIO_NUMBER)
    expect(screen.queryByRole("img")).toBeNull()
    // No playback is offered: there is no run to play.
    expect(screen.queryByRole("button", { name: "播放" })).toBeNull()
    expect(screen.queryByRole("button", { name: "暂停" })).toBeNull()
  })

  it("carries each walker along the route of its place as time passes, and moves nothing else", async () => {
    // Only the browser's animation frames are held back, so that the test moves the preview's time itself.
    vi.useFakeTimers({ toFake: ["requestAnimationFrame", "cancelAnimationFrame", "performance"] })
    const gateway = new FakeGateway()
    serveWalkingCampus(gateway, { job: "running" })
    mountWorkspace(gateway)
    await drawnPlan()
    await settle()

    const walkerAtStart = placeOf(WALK_PEDESTRIAN)
    const stationAtStart = placeOf(WALK_STATION)
    const fixedAtStart = placeOf(WALK_FIXED)
    expect(walkerAtStart).toEqual({ x: -40, y: -80 })

    await act(async () => {
      vi.advanceTimersByTime(5000)
    })
    // The walk is 1.6 m/s: five seconds in, the walker has gone 8 m up the first stretch of its route.
    const walkerLater = placeOf(WALK_PEDESTRIAN)
    expect(walkerLater.x).toBeCloseTo(-40, 6)
    expect(walkerLater.y).toBeCloseTo(-72, 0)
    expect(placeOf(WALK_STATION)).toEqual(stationAtStart)
    expect(placeOf(WALK_FIXED)).toEqual(fixedAtStart)
  })

  it("keeps the scene at its script's first moment where the person asks the browser for less motion", async () => {
    motionPreferred(true)
    vi.useFakeTimers({ toFake: ["requestAnimationFrame", "cancelAnimationFrame", "performance"] })
    const gateway = new FakeGateway()
    serveWalkingCampus(gateway, { job: "running" })
    mountWorkspace(gateway)
    await drawnPlan()
    await settle()
    const atStart = placeOf(WALK_PEDESTRIAN)

    await act(async () => {
      vi.advanceTimersByTime(8000)
    })
    expect(placeOf(WALK_PEDESTRIAN)).toEqual(atStart)
    // The scene is still the preview of its script, and still says so.
    expect(screen.getAllByText(SCRIPT_PREVIEW_LABEL).length).toBeGreaterThan(0)
  })

  it("reads the walker the scene follows at the foot of the scene, with nothing measured", async () => {
    const gateway = new FakeGateway()
    serveWalkingCampus(gateway, { job: "running" })
    const { container } = mountWorkspace(gateway)
    const strip = await screen.findByRole("region", { name: "终端实时读数" })
    await waitFor(() => expect(strip.textContent).toContain(WALK_PEDESTRIAN))

    expect(strip.textContent).toContain(WALK_PEDESTRIAN)
    expect(strip.textContent).toContain("行人终端")
    expect(strip.textContent).toContain(SCRIPT_PREVIEW_LABEL)
    expect(container.textContent ?? "").not.toMatch(RADIO_NUMBER)
  })

  it("asks the engine for no run where the address says nothing is to play", async () => {
    const gateway = new FakeGateway()
    serveWalkingCampus(gateway)
    mountWorkspace(gateway, "/twin?autoplay=0")

    await drawnPlan()
    await settle()
    expect(sessionsAskedOf(gateway)).toEqual([])
    expect(screen.getAllByText(SCRIPT_PREVIEW_LABEL).length).toBeGreaterThan(0)
  })

  it("asks the engine for no run where the place has no scene to run", async () => {
    const gateway = new FakeGateway()
    const venue = walkVenueFixture()
    gateway.answer("GET", "/api/v1/twin/venues", () => ({ status: 200, body: { venues: [venueSummaryOf(venue)] } }))
    gateway.answer("GET", `/api/v1/twin/venues/${venue.venue_id}/versions/${venue.version}`, () => ({ status: 200, body: venueResponseOf(venue) }))
    gateway.answer("GET", "/api/v1/twin/scenes", () => ({ status: 200, body: { bundles: [] } }))
    mountWorkspace(gateway)

    await drawnPlan()
    await settle()
    expect(sessionsAskedOf(gateway)).toEqual([])
  })

  it.each([
    ["refuses it for the boundary of a Live Site", 403, "只读"],
    ["has no engine to run it", 503, "引擎当前不可用"],
  ])("stays on the preview of its script and says what became of the run where the gateway %s", async (_what, status, words) => {
    const gateway = new FakeGateway()
    serveWalkingCampus(gateway, { sessionStatus: status })
    const { container } = mountWorkspace(gateway, "/twin", true)

    const said = await screen.findByText(new RegExp(`没有自动计算这个场景.*${words}`))
    expect(said).toBeDefined()
    expect(screen.getAllByText(SCRIPT_PREVIEW_LABEL).length).toBeGreaterThan(0)
    expect(screen.queryByRole("button", { name: "播放" })).toBeNull()
    expect(container.textContent ?? "").not.toMatch(RADIO_NUMBER)
    await settle()
    // The refusal is not taken as a reason to ask again.
    expect(sessionsAskedOf(gateway)).toEqual(["campus-walk-scene-granted-rr"])
  })
})

describe("the run the workspace asks for by itself", () => {
  it("is asked of the engine once, however often the page is mounted, and the workspace goes over to playing it", async () => {
    const gateway = new FakeGateway()
    serveWalkingCampus(gateway)
    const { container } = mountWorkspace(gateway, "/twin", true)

    // The scene is the preview of its script until the run is made...
    expect((await screen.findAllByText(SCRIPT_PREVIEW_LABEL)).length).toBeGreaterThan(0)
    // ...the run is asked for once, and read as a playback...
    await waitFor(() => expect(screen.getByRole("button", { name: "暂停" })).toBeDefined())
    expect(sessionsAskedOf(gateway)).toEqual(["campus-walk-scene-granted-rr"])
    expect(requestsForRun(gateway, "run-default-rr")).toBeGreaterThan(0)
    // ...and nothing says the scene is a preview any longer.
    await waitFor(() => expect(screen.queryByText(SCRIPT_PREVIEW_LABEL)).toBeNull())
    expect(screen.queryByRole("button", { name: "播放" })).toBeNull()
    expect(document.querySelector(".twin-workspace-status")?.textContent).toContain("run-default-rr")

    // The monitor reads the run's own numbers, which the preview never had: the playback plays by
    // itself, so the window on screen is whichever the playhead has reached, and each rate is a number of it.
    await waitFor(() => expect(rateOf("上行吞吐量")).toMatch(/^\d+\.\d{2} Mbit\/s$/))
    expect(rateOf("下行吞吐量")).toMatch(/^\d+\.\d{2} Mbit\/s$/)
    expect(container.textContent).toContain("Mbit/s")
  })

  it("runs the scene under another scheduler where a person chooses it, and shows that run's numbers alone", async () => {
    const gateway = new FakeGateway()
    serveWalkingCampus(gateway)
    mountWorkspace(gateway)

    await waitFor(() => expect(screen.getByRole("button", { name: "暂停" })).toBeDefined())
    expect(schedulersAskedOf(gateway)).toEqual(["rr"])

    // The scene advertises the two orders its uplink is granted by; the second is chosen.
    const policy = screen.getByRole("group", { name: "调度策略" })
    expect(within(policy).getByRole("radio", { name: "RR 等权轮询" })).toBeDefined()
    fireEvent.click(within(policy).getByRole("radio", { name: "PF 比例公平" }))

    // The scene is asked for again, under the other order...
    await waitFor(() => expect(schedulersAskedOf(gateway)).toEqual(["rr", "pf"]))
    // ...and the run on screen is the one made under it.
    await waitFor(() => expect(document.querySelector(".twin-workspace-status")?.textContent).toContain("run-default-pf"))
    await waitFor(() => expect(screen.getByRole("button", { name: "暂停" })).toBeDefined())
    expect((within(screen.getByRole("group", { name: "调度策略" })).getByRole("radio", { name: "PF 比例公平" }) as HTMLInputElement).checked).toBe(true)
    expect(sessionsAskedOf(gateway)).toEqual(["campus-walk-scene-granted-rr", "campus-walk-scene-granted-rr"])
  })

  it("offers no scheduler to choose where the scene's stations take fixed turns, and divides no blocks", async () => {
    const gateway = new FakeGateway()
    serveWalkingCampus(gateway, { scene: walkBundleFixture({ scheduler: null }) })
    mountWorkspace(gateway)

    await drawnPlan()
    await settle()
    expect(screen.queryByRole("group", { name: "调度策略" })).toBeNull()
    expect(screen.queryByText("PRB 分配")).toBeNull()
    expect(screen.queryAllByRole("meter")).toHaveLength(0)
  })

  it("lets a person choose a terminal from the monitor and take the view along after it", async () => {
    restoreBrowser = stubWebGL()
    const gateway = new FakeGateway()
    serveWalkingCampus(gateway, { job: "running" })
    mountWorkspace(gateway)
    await waitFor(() => expect(mainView().view).toBe("overview"))

    const list = await screen.findByRole("list", { name: "监测的终端" })
    fireEvent.click(within(list).getByText(WALK_FIXED))
    expect(screen.getByRole("region", { name: "终端实时读数" }).textContent).toContain(WALK_FIXED)

    fireEvent.click(within(list).getByRole("button", { name: `跟随 ${WALK_PEDESTRIAN}` }))
    expect(mainView()).toEqual({ view: "follow", followed: WALK_PEDESTRIAN })
    expect(screen.getByRole("region", { name: "终端实时读数" }).textContent).toContain(WALK_PEDESTRIAN)
  })
})

describe("what decides the monitor of the scene", () => {
  it("is what the scene and the run have, and never which place the scene was made in", async () => {
    const specifier = ["node", "fs"].join(":")
    const fs = (await import(specifier)) as { readFileSync(path: string, encoding: string): string }
    // No page, monitor or frame of the workspace names a place to decide what to show: the one list
    // of places the workspace names is the bar's own, and it decides only what the bar offers.
    for (const file of ["src/twin/workspace/VenueMode.tsx", "src/twin/workspace/TwinWorkspace.tsx", "src/twin/workspace/TwinWorkspaceFrame.tsx", "src/twin/panels/MonitorDock.tsx"]) {
      const source = fs.readFileSync(file, "utf8")
      expect(source, file).not.toMatch(/campus-walk|campus-binjiang|campus-small|lab-studio|factory-demo|high-speed-hetero/)
      expect(source, file).not.toMatch(/venue(?:_id|Id)?\s*===?\s*["']/)
    }
    const offered = fs.readFileSync("src/twin/workspace/useVenueChoices.ts", "utf8")
    expect(offered).toContain('["campus-walk", "campus-binjiang"]')
  })
})
