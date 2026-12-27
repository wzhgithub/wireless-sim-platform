import { fireEvent, render, screen, waitFor } from "@testing-library/react"
import { MemoryRouter } from "react-router-dom"
import type { ReactElement } from "react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { SessionProvider } from "../../session/SessionContext"
import { FakeGateway } from "../../testing/fakeGateway"
import { enginesWithoutLenaFixture, highSpeedPresetFixture, highSpeedVenueResponse, PRESET_VENUE_ID } from "../../twin/highspeed/highspeedFixtures"
import { FakeSocket, forgetSockets } from "../../twin/realtime/fakeSocket"
import { streamListFixture, streamSnapshotFixture } from "../../twin/realtime/realtimeFixtures"
import type { TwinScene } from "../../twin/shared/twinScene"
import { serveWorkbenchGateway } from "../../twin/workbench/workbenchStandIn"
import { HighSpeedHeteroPage } from "./HighSpeedHeteroPage"
import { TwinWorkbenchPage } from "./TwinWorkbenchPage"

/**
 * The scene a mode of the Twin Workspace hands its viewport is seen at the viewport itself: the
 * plan stands in for the views here, and keeps every scene it is given. A mode draws its scene
 * again only when something the scene reads changes — the place, the run's shape, the window, the
 * selection or the scenario's Traffic Flows. A render that changes none of them hands the viewport
 * the scene it already had; the three-dimensional scene is otherwise updated for each of them.
 */

vi.setConfig({ testTimeout: 30000 })

const handed = vi.hoisted((): TwinScene[] => [])
vi.mock("../../twin/viewport2d/Viewport2D", () => ({
  Viewport2D: ({ scene }: { readonly scene: TwinScene }): ReactElement | null => {
    handed.push(scene)
    return null
  },
}))

/** Acts on the page and says whether every scene the viewport was handed meanwhile is the one it had. */
function handsTheSameScene(act: () => void): boolean {
  const before = handed.length
  act()
  // The page was drawn again for what was done, and nothing the scene reads had changed.
  expect(handed.length).toBeGreaterThan(before)
  const kept = handed[before - 1]
  return kept !== undefined && handed.slice(before).every((scene) => scene === kept)
}

beforeEach(() => {
  handed.length = 0
  forgetSockets()
  vi.stubGlobal("WebSocket", FakeSocket)
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe("the scene a mode hands its viewport", () => {
  it("the workbench hands the scene it already had to a render that changed nothing the scene reads", async () => {
    const standIn = serveWorkbenchGateway()
    vi.stubGlobal("fetch", standIn.fetch)
    render(
      <MemoryRouter initialEntries={["/twin/workbench"]}>
        <SessionProvider fetch={standIn.fetch}>
          <TwinWorkbenchPage />
        </SessionProvider>
      </MemoryRouter>,
    )
    // The run is opened on the scene, and the page waits on it no longer.
    await waitFor(() => expect(screen.getByRole("button", { name: "播放" })).toBeDefined(), { timeout: 15000 })

    // A layer of the scene is hidden: the page is drawn again, and nothing the scene reads changes.
    expect(handsTheSameScene(() => fireEvent.click(screen.getByRole("checkbox", { name: "图例" })))).toBe(true)
  })

  it("the corridor hands the scene it already had to a render that changed nothing the scene reads", async () => {
    const gateway = new FakeGateway()
    gateway.answer("GET", "/api/v1/twin/presets/high-speed-heterogeneous", () => ({ status: 200, body: highSpeedPresetFixture() }))
    gateway.answer("GET", `/api/v1/twin/venues/${PRESET_VENUE_ID}/versions/1.0.0`, () => ({ status: 200, body: highSpeedVenueResponse() }))
    gateway.answer("GET", "/api/v1/twin/engines", () => ({ status: 200, body: enginesWithoutLenaFixture() }))
    gateway.answer("GET", "/api/v1/runs", () => ({ status: 200, body: [] }))
    gateway.answer("GET", "/api/v1/realtime/streams", () => ({ status: 200, body: streamListFixture() }))
    gateway.answer("GET", "/api/v1/realtime/streams/site-lab-01/snapshot", () => ({ status: 200, body: streamSnapshotFixture([]) }))
    vi.stubGlobal("fetch", gateway.fetch)
    render(
      <MemoryRouter initialEntries={["/twin/high-speed"]}>
        <SessionProvider fetch={gateway.fetch}>
          <HighSpeedHeteroPage />
        </SessionProvider>
      </MemoryRouter>,
    )
    // The scene is the preset's own cast once the preset is read.
    await waitFor(() => expect(handed.at(-1)?.nodes.length ?? 0).toBeGreaterThan(0))

    // Another page of the dock is opened: the mode is drawn again, and nothing the scene reads changes.
    expect(handsTheSameScene(() => fireEvent.click(screen.getByRole("tab", { name: /^基站/ })))).toBe(true)
  })
})
