import { fireEvent, render, screen, within } from "@testing-library/react"
import type { ReactElement } from "react"
import { describe, expect, it, vi } from "vitest"
import { MemoryRouter } from "react-router-dom"
import { TwinWorkspaceFrame } from "./TwinWorkspaceFrame"
import type { WorkspaceTab } from "./TwinWorkspaceFrame"
import { WorkspaceDrawer } from "./WorkspaceDrawer"
import { TwinPageProviders } from "../shared/TwinPageProviders"
import { SessionProvider } from "../../session/SessionContext"
import { FakeGateway } from "../../testing/fakeGateway"
import { SCRIPT_PREVIEW_LABEL } from "../shared/scriptPreviewMotion"

/** What a twin page is mounted inside in the console: a router, a session and the twin's own providers. */
function Inside({ children }: { readonly children: ReactElement }) {
  return (
    <MemoryRouter>
      <SessionProvider fetch={new FakeGateway().fetch}>
        <TwinPageProviders>{children}</TwinPageProviders>
      </SessionProvider>
    </MemoryRouter>
  )
}

/**
 * The frame of the Twin Workspace on its own: how its pages are offered, what the bar above the
 * scene says, what stands under the scene and over it, and how the dock beside the scene answers the
 * address. What each mode draws into the frame is tested with that mode.
 */

/** The five pages every mode of the workspace brings; the monitor is a mode's to bring. */
const OTHER_PAGES = {
  overview: "概览页的内容",
  stations: "基站页的内容",
  terminals: "终端页的内容",
  experiments: "实验页的内容",
  data: "数据页的内容",
} as const

/** The pages of the dock where the mode brings a monitor too, as the opening view does. */
const PAGES: Readonly<Record<WorkspaceTab, string>> = { monitor: "监测页的内容", ...OTHER_PAGES }

const STATUS = {
  venue: { choices: [{ id: "campus-binjiang", label: "滨江科创园" }], chosen: "campus-binjiang", onChoose: () => undefined },
  scene: "滨河园区",
  run: "run-1",
  simTimeS: 12.5,
  durationS: 60,
  playing: true,
  engine: "Python 引擎",
  host: { jobs_running: 1, max_job_workers: 2, gpu_slots_in_use: null, gpu_worker_slots: 1 },
  simplification: <span>数字由引擎算出。</span>,
} as const

function renderFrame(tab: WorkspaceTab = "overview"): void {
  render(
    <Inside>
      <TwinWorkspaceFrame
        status={STATUS}
        stage={<p>场景</p>}
        playback={<p>回放</p>}
        numbers={<p>数字</p>}
        tab={tab}
        onTabChange={() => undefined}
        counts={{ stations: 5, terminals: 200 }}
        panels={OTHER_PAGES}
        timeline={{ title: "实验时间轴", children: <p>时间轴的内容</p> }}
      />
    </Inside>,
  )
}

/** The bar above the scene, as the frame draws it on its own. */
const bar = (): HTMLElement => {
  const found = screen.getByRole("heading", { level: 1, name: "数字孪生工作区" }).closest<HTMLElement>(".twin-workspace-status")
  if (found === null) {
    throw new Error("the bar above the scene is not there")
  }
  return found
}

describe("the frame of the Twin Workspace", () => {
  it("offers the five pages of the panel as tabs, and shows the one chosen alone", () => {
    renderFrame("stations")
    const tabs = screen.getByRole("tablist", { name: "数字孪生工作区面板" })
    const names = within(tabs).getAllByRole("tab").map((tab) => tab.textContent)
    expect(names).toEqual(["概览", "基站5", "终端200", "实验", "数据"])
    expect(within(tabs).getByRole("tab", { name: /^基站/ }).getAttribute("aria-selected")).toBe("true")
    // The page chosen is on screen, and the others are not: hidden by the HTML's own attribute.
    expect(screen.getByText("基站页的内容").closest("[role=tabpanel]")?.hasAttribute("hidden")).toBe(false)
    for (const page of ["概览页的内容", "终端页的内容", "实验页的内容", "数据页的内容"]) {
      expect(screen.getByText(page).closest("[role=tabpanel]")?.hasAttribute("hidden")).toBe(true)
    }
    expect(screen.queryByRole("tabpanel", { name: /^终端/ })).toBeNull()
  })

  it("offers the monitor of the scene as the first page of the dock where the mode brings one", () => {
    render(
      <Inside>
        <TwinWorkspaceFrame status={STATUS} stage={<p>场景</p>} tab="overview" onTabChange={() => undefined} panels={PAGES} />
      </Inside>,
    )
    const tabs = screen.getByRole("tablist", { name: "数字孪生工作区面板" })
    expect(within(tabs).getAllByRole("tab").map((tab) => tab.textContent)).toEqual(["监测", "概览", "基站", "终端", "实验", "数据"])
  })

  it("names in the bar above the scene the place, the run, the time, the engine, the load of the host and what the scene simplifies", () => {
    renderFrame()
    const text = bar().textContent ?? ""
    expect(text).toContain("滨江科创园")
    expect(text).toContain("滨河园区")
    expect(text).toContain("run-1")
    expect(text).toContain("00:12.5 / 01:00.0")
    expect(text).toContain("Python 引擎")
    expect(text).toContain("作业 1/2 · 推理槽位 —/1")
    expect(text).toContain("仿真运行中")
    expect(text).toContain("数字由引擎算出。")
    // The place is chosen in the bar.
    expect(within(bar()).getByRole("combobox", { name: "场所" })).toBeDefined()
  })

  it("says a run that is not on screen is not running, and leaves what it does not know as a dash", () => {
    render(
      <Inside>
        <TwinWorkspaceFrame
          status={{
            venue: null,
            scene: null,
            run: null,
            simTimeS: null,
            durationS: null,
            playing: null,
            engine: null,
            host: null,
            simplification: <span>没有打开场景。</span>,
          }}
          stage={<p>场景</p>}
          tab="overview"
          onTabChange={() => undefined}
          panels={OTHER_PAGES}
        />
      </Inside>,
    )
    const text = bar().textContent ?? ""
    expect(text).toContain("未运行")
    expect(text).toContain("主机—")
    expect(text).toContain("引擎—")
  })

  it("says the scene on screen is a preview of its script, and that nothing of the radio was computed, where the page shows the script's own motion and no run", () => {
    const view = render(
      <Inside>
        <TwinWorkspaceFrame
          status={{ ...STATUS, run: null, simTimeS: null, durationS: null, playing: null, engine: null, preview: true }}
          stage={<p>场景</p>}
          tab="overview"
          onTabChange={() => undefined}
          panels={OTHER_PAGES}
        />
      </Inside>,
    )
    const text = bar().textContent ?? ""
    expect(text).toContain(SCRIPT_PREVIEW_LABEL)
    expect(text).not.toContain("未运行")

    // The engine's work is said first, whatever is on screen: the preview goes on while it computes.
    view.rerender(
      <Inside>
        <TwinWorkspaceFrame
          status={{ ...STATUS, run: null, simTimeS: null, durationS: null, playing: null, engine: null, preview: true, computing: true }}
          stage={<p>场景</p>}
          tab="overview"
          onTabChange={() => undefined}
          panels={OTHER_PAGES}
        />
      </Inside>,
    )
    expect(bar().textContent).toContain("计算中")
    expect(bar().textContent).not.toContain(SCRIPT_PREVIEW_LABEL)
  })

  it("says the engine is computing while it computes, whatever run is on screen, so that the word never reads against the line under it", () => {
    const status = { venue: null, scene: "实验室：工作台", engine: "Python 引擎", host: null, simplification: <p role="status">正在精确计算：打开场景…</p> }
    const frame = (run: string | null, playing: boolean | null, computing: boolean) => (
      <Inside>
        <TwinWorkspaceFrame
          status={{ ...status, run, playing, computing, simTimeS: run === null ? null : 12, durationS: run === null ? null : 60 }}
          stage={<p>场景</p>}
          tab="overview"
          onTabChange={() => undefined}
          panels={OTHER_PAGES}
        />
      </Inside>
    )
    /** The state words the bar shows, among the ones it can show. */
    const words = (): string[] => {
      const shown = bar()
      return ["计算中", "已暂停", "仿真运行中", "未运行"].filter((word) => within(shown).queryByText(word) !== null)
    }

    // The first exact computation of a scene: nothing is on screen yet, and the engine is at work.
    const view = render(frame(null, null, true))
    expect(words()).toEqual(["计算中"])

    // An edit of a run on screen is being recomputed: computing, not paused.
    view.rerender(frame("run-1", false, true))
    expect(words()).toEqual(["计算中"])

    // Nothing is being computed: the word is the run's own.
    view.rerender(frame("run-1", false, false))
    expect(words()).toEqual(["已暂停"])
    view.rerender(frame("run-1", true, false))
    expect(words()).toEqual(["仿真运行中"])
  })
})

describe("what stands under the scene and over it", () => {
  it("docks the playback under the scene, beneath what the scene's foot says of the node on screen, and floats none of it over the scene", () => {
    render(
      <Inside>
        <TwinWorkspaceFrame
          status={STATUS}
          stage={<p>场景</p>}
          live={<p>行人 A 的实时读数</p>}
          playback={<p>回放</p>}
          tab="overview"
          onTabChange={() => undefined}
          panels={OTHER_PAGES}
        />
      </Inside>,
    )
    // The scene itself is left to the scene: nothing of the playback is drawn over it.
    const stage = screen.getByRole("region", { name: "场景" })
    expect(within(stage).queryByText("回放")).toBeNull()
    expect(within(stage).queryByText("行人 A 的实时读数")).toBeNull()
    // The scene, what its foot says and the playback stand in one card, in that order.
    const card = stage.closest(".twin-workspace-scene")
    if (card === null) {
      throw new Error("the scene does not stand in its card")
    }
    expect(within(card as HTMLElement).getByText("行人 A 的实时读数").closest(".twin-workspace-live")).not.toBeNull()
    expect(within(card as HTMLElement).getByText("回放").closest(".twin-workspace-transport")).not.toBeNull()
    expect(card.querySelector(".twin-workspace-stage + .twin-workspace-live + .twin-workspace-transport")).not.toBeNull()
    // The dock and the scene's card stand side by side, each a region of its own.
    expect(within(screen.getByRole("complementary", { name: "数字孪生工作区面板" })).queryByText("回放")).toBeNull()
  })

  it("shows over the scene, as a pill of glass, what the page has to say while the scene waits", () => {
    render(
      <Inside>
        <TwinWorkspaceFrame
          status={STATUS}
          stage={<p>场景</p>}
          notice={<p role="status">{SCRIPT_PREVIEW_LABEL}</p>}
          tab="overview"
          onTabChange={() => undefined}
          panels={OTHER_PAGES}
        />
      </Inside>,
    )
    const pill = screen.getByText(SCRIPT_PREVIEW_LABEL).closest(".twin-float-notice")
    if (pill === null) {
      throw new Error("the notice is not shown as a pill over the scene")
    }
    expect(screen.getByRole("region", { name: "场景" }).contains(pill)).toBe(true)
  })

  it("carries the stylesheet that lays the screen out: the scene fills its card, the dock stands beside it, and a narrow window stacks them", async () => {
    const specifier = ["node", "fs"].join(":")
    const fs = (await import(specifier)) as { readFileSync(path: string, encoding: string): string }
    const css = fs.readFileSync("src/twin/workspace/workspace.css", "utf8")
    expect(css).toMatch(/\.twin-workspace-scene\s*\{[^}]*grid-area:\s*scene/)
    expect(css).toMatch(/\.twin-workspace-dock\s*\{[^}]*grid-area:\s*dock/)
    expect(css).toMatch(/\.twin-workspace-dock-page\[hidden\]\s*\{[^}]*display:\s*none/)
    // The scene gives its card all the room the strips under it leave.
    expect(css).toMatch(/\.twin-workspace-scene\s*\{[^}]*min-height:\s*0/)
    expect(css).toMatch(/\.twin-workspace-stage\s*\{[^}]*flex:\s*1/)
    // Under 760 pixels the scene stands above and the panels below, as the reference page does.
    // The condition is the exact complement of the one the console's root keeps its two rules
    // behind (width >= 760px, in src/layout/ConsoleLayout.tsx), so that at every width exactly
    // one of the two lays the screen out.
    const narrow = css.indexOf("@media (width < 760px)")
    expect(narrow).toBeGreaterThanOrEqual(0)
    expect(css.slice(narrow)).toMatch(/\.twin-workspace-stage\s*\{[^}]*height:\s*58svh/)
    expect(css.slice(narrow)).toMatch(/\.twin-workspace-dock\s*\{[^}]*order:\s*3/)
    expect(css).not.toMatch(/https?:\/\//)
  })

  it("draws what floats over the scene as pills of glass on the console's own values, and takes no colour from anywhere else", async () => {
    const specifier = ["node", "fs"].join(":")
    const fs = (await import(specifier)) as { readFileSync(path: string, encoding: string): string }
    const css = fs.readFileSync("src/twin/workspace/workspace.css", "utf8")
    // A pill of glass: nearly white, blurred through to the scene under it, with the tile's corners and shadow.
    const glass = /\.twin-float\s*\{([^}]*)\}/.exec(css)?.[1] ?? ""
    for (const rule of [/backdrop-filter:\s*blur/, /border-radius:\s*var\(--corner-tile\)/, /box-shadow:\s*var\(--elevation-tile\)/, /background:[^;]*var\(--card\)/]) {
      expect(glass, String(rule)).toMatch(rule)
    }
    // Every colour is one of the design system's variables, so the workspace reads as well on the dark scheme as on the light one.
    expect(css).not.toMatch(/#[0-9a-fA-F]{3,8}\b/)
    expect(css).not.toMatch(/\b(?:rgb|hsl)a?\(/)
  })

  it("keeps the page of the dock and the timeline the containing block of what they clip, so that nothing in them makes the document taller than the window", async () => {
    const specifier = ["node", "fs"].join(":")
    const fs = (await import(specifier)) as { readFileSync(path: string, encoding: string): string }
    const css = fs.readFileSync("src/twin/workspace/workspace.css", "utf8")
    // Both scroll what they hold. An absolutely positioned element in them that has no positioned
    // ancestor — the visually hidden caption every table carries — takes the page itself as its
    // containing block: it escapes their clipping, stands far below the window, and the document
    // becomes scrollable, so that a wheel over the console's bar pushes the whole workspace up
    // and leaves the window blank below it. A container that clips is the containing block of what
    // it holds. (The test runner lays nothing out; the photograph and the probe in a real browser
    // are the proof, this stands as a guard on the rule.)
    for (const selector of [".twin-workspace-dock-page", ".twin-workspace-timeline"]) {
      const rule = new RegExp(`${selector.replace(".", "\\.")}\\s*\\{[^}]*position:\\s*relative`)
      expect(css).toMatch(rule)
    }
  })
})

describe("the dock beside the scene, as the address asks for it", () => {
  const dock = (): HTMLElement | null => screen.queryByRole("complementary", { name: "数字孪生工作区面板" })
  const chosenPage = (): string | null => document.querySelector('[role="tab"][aria-selected="true"]')?.getAttribute("data-tab") ?? null

  const frame = (panel: "open" | "collapsed" | "monitor" | "edit" | "analysis", onPanelChange?: (panel: "open" | "collapsed" | "monitor" | "edit" | "analysis") => void) => (
    <Inside>
      <TwinWorkspaceFrame status={STATUS} stage={<p>场景</p>} tab="overview" onTabChange={() => undefined} panels={PAGES} panel={panel} onPanelChange={onPanelChange} />
    </Inside>
  )

  it("stands open, on the page the mode chose, where the address says nothing of it", () => {
    render(frame("open"))
    expect(dock()).not.toBeNull()
    expect(chosenPage()).toBe("overview")
    expect(screen.queryByRole("button", { name: "展开面板" })).toBeNull()
  })

  it("is kept closed where the address asks for a collapsed dock, and the scene has the way to open it", () => {
    const onPanelChange = vi.fn()
    render(frame("collapsed", onPanelChange))
    expect(dock()).toBeNull()
    expect(screen.queryByRole("tablist")).toBeNull()

    // The way back stands over the scene, at the edge where the dock would be.
    const opener = screen.getByRole("button", { name: "展开面板" })
    expect(screen.getByRole("region", { name: "场景" }).contains(opener)).toBe(true)
    fireEvent.click(opener)
    expect(onPanelChange).toHaveBeenCalledTimes(1)
    expect(onPanelChange).toHaveBeenCalledWith("open")
  })

  it("opens again by its button where the address asks for a collapsed dock and no one is there to be asked", () => {
    render(frame("collapsed"))
    expect(dock()).toBeNull()
    fireEvent.click(screen.getByRole("button", { name: "展开面板" }))
    expect(dock()).not.toBeNull()
    expect(screen.queryByRole("button", { name: "展开面板" })).toBeNull()
  })

  it.each([
    ["monitor", "monitor", "the monitor of the scene"],
    ["edit", "experiments", "the experiment, where a scene is opened to be computed and changed"],
    ["analysis", "data", "the data, where what a run measured is read"],
  ] as const)("opens on the page the address names by %s — %s", (panel, page, _what) => {
    render(frame(panel))
    expect(dock()).not.toBeNull()
    expect(chosenPage()).toBe(page)
  })

  it("opens on the page the mode chose where the address names a page the dock does not have", () => {
    render(
      <Inside>
        <TwinWorkspaceFrame status={STATUS} stage={<p>场景</p>} tab="stations" onTabChange={() => undefined} panels={OTHER_PAGES} panel="monitor" />
      </Inside>,
    )
    expect(chosenPage()).toBe("stations")
  })

  it("asks for the dock to be simply open where a person leaves the page the address named", () => {
    const onTabChange = vi.fn()
    const onPanelChange = vi.fn()
    render(
      <Inside>
        <TwinWorkspaceFrame status={STATUS} stage={<p>场景</p>} tab="overview" onTabChange={onTabChange} panels={PAGES} panel="monitor" onPanelChange={onPanelChange} />
      </Inside>,
    )
    expect(chosenPage()).toBe("monitor")

    fireEvent.click(screen.getByRole("tab", { name: /^终端/ }))
    expect(onTabChange).toHaveBeenCalledWith("terminals")
    expect(onPanelChange).toHaveBeenCalledWith("open")
  })

  it("changes nothing in the address where a person leaves a page the mode chose", () => {
    const onPanelChange = vi.fn()
    render(
      <Inside>
        <TwinWorkspaceFrame status={STATUS} stage={<p>场景</p>} tab="overview" onTabChange={() => undefined} panels={PAGES} panel="open" onPanelChange={onPanelChange} />
      </Inside>,
    )
    fireEvent.click(screen.getByRole("tab", { name: /^终端/ }))
    expect(onPanelChange).not.toHaveBeenCalled()
  })

  it("offers, while it stands open, the way to close it", () => {
    const onPanelChange = vi.fn()
    render(frame("open", onPanelChange))
    const closer = screen.getByRole("button", { name: "收起面板" })
    expect(dock()?.contains(closer)).toBe(true)
    fireEvent.click(closer)
    expect(onPanelChange).toHaveBeenCalledWith("collapsed")
  })
})

describe("a drawer of the workspace", () => {
  it("is named by its title, offers its way of closing, and closes by it or by the Escape key", () => {
    const onClose = vi.fn()
    const view = render(
      <Inside>
        <WorkspaceDrawer title="动作导演" description="加入一个定时动作。" onClose={onClose}>
          <p>抽屉的内容</p>
        </WorkspaceDrawer>
      </Inside>,
    )
    const drawer = screen.getByRole("dialog", { name: "动作导演" })
    expect(within(drawer).getByRole("heading", { level: 2 }).textContent).toBe("动作导演")
    expect(within(drawer).getByText("抽屉的内容")).toBeDefined()

    fireEvent.click(within(drawer).getByRole("button", { name: "关闭动作导演" }))
    fireEvent.keyDown(document, { key: "Escape" })
    expect(onClose).toHaveBeenCalledTimes(2)

    // A page that goes away lets the key go.
    view.unmount()
    fireEvent.keyDown(document, { key: "Escape" })
    expect(onClose).toHaveBeenCalledTimes(2)
  })

  it("standing over the whole room, closes by a press on what is behind it", () => {
    const onClose = vi.fn()
    render(
      <Inside>
        <WorkspaceDrawer title="演示实验库" onClose={onClose} size="wide">
          <p>一页的内容</p>
        </WorkspaceDrawer>
      </Inside>,
    )
    fireEvent.click(screen.getByRole("button", { name: "收起演示实验库" }))
    expect(onClose).toHaveBeenCalledTimes(1)
  })
})
