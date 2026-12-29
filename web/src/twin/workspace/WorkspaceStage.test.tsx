import { fireEvent, render, screen, waitFor } from "@testing-library/react"
import { useState } from "react"
import type { ReactElement } from "react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { playbackMetaFixture, venueFixture } from "../api/twinFixtures"
import type { PlaybackMetaJson } from "../api/types"
import { resetStandIn } from "../constellation/webglStandIn"
import { buildTwinScene } from "../shared/twinScene"
import { useCameraControls } from "../viewport3d/cameraControls"
import type { WorkspaceStageProps } from "./WorkspaceStage"
import { WorkspaceStage } from "./WorkspaceStage"
import { stubWebGL } from "./workspaceFixtures"

/**
 * The stage of the Twin Workspace as a page of the opening view hands it what the address asks: the
 * view, the terminal followed and whether the small view is shown. The stage changes nothing in the
 * viewports; it gives them the page's camera and the page's word, and what they draw is read from
 * what each view says it shows.
 */

/** The cast of a run with walkers and cars among its terminals: odd ones walk, even ones drive. */
const meta: PlaybackMetaJson = {
  ...playbackMetaFixture({ stationCount: 2, terminalCount: 6 }),
  nodes: playbackMetaFixture({ stationCount: 2, terminalCount: 6 }).nodes.map((node, index) =>
    node.role === "terminal" ? { ...node, terminal_type: index % 2 === 0 ? "pedestrian" : "agv" } : node,
  ),
}
const scene = buildTwinScene({ venue: venueFixture(), meta, frame: null, selectedNodeId: null })

/** The browser's own way of a canvas's context and an element's size, given back after each test. */
let restoreBrowser: () => void = () => undefined

beforeEach(() => {
  restoreBrowser = stubWebGL()
})

afterEach(() => {
  restoreBrowser()
  vi.unstubAllGlobals()
  resetStandIn()
})

/** The stage with the camera a page keeps, told what the address asks. */
function Harness({ asked }: { readonly asked: Partial<WorkspaceStageProps> }): ReactElement {
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null)
  // As the opening view keeps its camera: the follow view falls back on the terminal the address names.
  const camera = useCameraControls(selectedNodeId, asked.followNodeId ?? null)
  return (
    <>
      <output aria-label="相机指令">{`${camera.order.preset}#${String(camera.order.serial)}`}</output>
      <WorkspaceStage
        scene={scene}
        selectedNodeId={selectedNodeId}
        onSelect={setSelectedNodeId}
        camera={camera}
        mode="3d"
        basemapUri={null}
        planView={null}
        onViewChange={() => undefined}
        {...asked}
      />
    </>
  )
}

/** The view that fills the viewport, by what it says it shows. (The stage's own wrapper carries the role's name too; the viewport's view is the one that says what it shows.) */
const mainView = (): { readonly view: string | null; readonly followed: string | null } => {
  const found = document.querySelector<HTMLElement>('[data-viewport-role="main"][data-view]')
  return { view: found?.getAttribute("data-view") ?? null, followed: found?.getAttribute("data-followed-node") ?? null }
}

/** The small view in the corner of the scene, by what it says it shows; null where none is shown. */
const smallView = (): { readonly view: string | null; readonly followed: string | null } | null => {
  const found = document.querySelector<HTMLElement>('[data-viewport-role="inset"]')
  return found === null ? null : { view: found.getAttribute("data-view"), followed: found.getAttribute("data-followed-node") }
}

/** Waits until the three-dimensional scene is being drawn, as the browser has given it a context. */
const drawn = (): Promise<HTMLElement> => waitFor(() => {
  const region = screen.getByRole("region", { name: "三维场景视图" })
  if (region.getAttribute("data-mode") !== "webgl") {
    throw new Error("the scene is not drawn in three dimensions")
  }
  return region
})

describe("the stage as the address asks for it", () => {
  it("takes the view the address names when the place is shown, and again when the address names another", async () => {
    const view = render(<Harness asked={{ askedView: "follow", followNodeId: "ue-003" }} />)
    await drawn()
    expect(mainView()).toEqual({ view: "follow", followed: "ue-003" })

    view.rerender(<Harness asked={{ askedView: "top-down", followNodeId: "ue-003" }} />)
    expect(mainView()).toEqual({ view: "top-down", followed: null })

    // Where the address stops naming a view, the camera stays where the page left it.
    view.rerender(<Harness asked={{ followNodeId: "ue-003" }} />)
    expect(mainView()).toEqual({ view: "top-down", followed: null })
  })

  it("leaves the view to the page where the address names none: the whole place", async () => {
    render(<Harness asked={{}} />)
    await drawn()
    expect(mainView()).toEqual({ view: "overview", followed: null })
    // The place's own reset is the camera's second request: the first is the whole place it starts on.
    expect(screen.getByRole("status", { name: "相机指令" }).textContent).toBe("overview#2")
  })

  it("follows the terminal the address names where a person asks for the follow view and has chosen none", async () => {
    render(<Harness asked={{ followNodeId: "ue-005" }} />)
    await drawn()
    // The view is taken from the viewport's own control, as a person takes it.
    fireEvent.click(await screen.findByRole("button", { name: /^跟随/ }))
    expect(mainView()).toEqual({ view: "follow", followed: "ue-005" })
  })

  it("shows the small view from the start in three dimensions, following the terminal the address names", async () => {
    render(<Harness asked={{ followNodeId: "ue-005" }} />)
    await drawn()
    expect(mainView()).toEqual({ view: "overview", followed: null })
    expect(smallView()).toEqual({ view: "follow", followed: "ue-005" })
  })

  it("has the small view follow the scene's own walker where the address names no terminal", async () => {
    render(<Harness asked={{}} />)
    await drawn()
    expect(smallView()).toEqual({ view: "follow", followed: "ue-001" })
  })

  it("keeps the small view closed where the address asks for none, until a person opens it", async () => {
    render(<Harness asked={{ pipDefaultOpen: false }} />)
    await drawn()
    expect(smallView()).toBeNull()
    expect(screen.getByRole("button", { name: "显示小窗" })).toBeDefined()
  })

  it("opens the small view where the address asks for one, even where the page keeps it to the whole place", async () => {
    render(<Harness asked={{ pipDefaultOpen: true, askedView: "follow", followNodeId: "ue-003" }} />)
    await drawn()
    // The view that fills the viewport follows the walker, so the small one shows the whole place.
    expect(mainView()).toEqual({ view: "follow", followed: "ue-003" })
    expect(smallView()).toEqual({ view: "overview", followed: null })
  })

  it("carries the page's word of the small view again each time the address changes it", async () => {
    const view = render(<Harness asked={{ pipDefaultOpen: false }} />)
    await drawn()
    expect(smallView()).toBeNull()

    view.rerender(<Harness asked={{ pipDefaultOpen: true }} />)
    expect(smallView()).toEqual({ view: "follow", followed: "ue-001" })

    view.rerender(<Harness asked={{ pipDefaultOpen: false }} />)
    expect(smallView()).toBeNull()
  })
})

describe("the stage drawn as a plan", () => {
  it("keeps to the plan's own view: a named view is taken there too, and no second plan is opened for the small view", () => {
    render(
      <div>
        <PlanHarness />
      </div>,
    )
    const plan = screen.getByRole("application", { name: "场所平面图" })
    expect(plan).toBeDefined()
    expect(screen.getByRole("status", { name: "相机指令" }).textContent).toBe("top-down#3")
    expect(document.querySelectorAll('[data-viewport-role="inset"]')).toHaveLength(0)
  })
})

/** The stage on the plan, asked for a named view. */
function PlanHarness(): ReactElement {
  const camera = useCameraControls(null)
  return (
    <>
      <output aria-label="相机指令">{`${camera.order.preset}#${String(camera.order.serial)}`}</output>
      <WorkspaceStage scene={scene} selectedNodeId={null} onSelect={() => undefined} camera={camera} mode="plan" basemapUri={null} planView={null} onViewChange={() => undefined} askedView="top-down" pipDefaultOpen={true} />
    </>
  )
}
