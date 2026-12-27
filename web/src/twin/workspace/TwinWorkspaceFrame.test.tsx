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
 * scene says, and how a drawer stands over the scene. What each mode draws into the frame is
 * tested with that mode.
 */

const PAGES: Readonly<Record<WorkspaceTab, string>> = {
  overview: "概览页的内容",
  stations: "基站页的内容",
  terminals: "终端页的内容",
  experiments: "实验页的内容",
  data: "数据页的内容",
}

function renderFrame(tab: WorkspaceTab = "overview"): void {
  render(
    <Inside>
      <TwinWorkspaceFrame
        status={{
          venue: { choices: [{ id: "campus-binjiang", label: "滨江科创园" }], chosen: "campus-binjiang", onChoose: () => undefined },
          scene: "滨河园区",
          run: "run-1",
          simTimeS: 12.5,
          durationS: 60,
          playing: true,
          engine: "Python 引擎",
          host: { jobs_running: 1, max_job_workers: 2, gpu_slots_in_use: null, gpu_worker_slots: 1 },
          simplification: <span>数字由引擎算出。</span>,
        }}
        stage={<p>场景</p>}
        playback={<p>回放</p>}
        numbers={<p>数字</p>}
        tab={tab}
        onTabChange={() => undefined}
        counts={{ stations: 5, terminals: 200 }}
        panels={PAGES}
        timeline={{ title: "实验时间轴", children: <p>时间轴的内容</p> }}
      />
    </Inside>,
  )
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

  it("names in the bar above the scene the place, the run, the time, the engine, the load of the host and what the scene simplifies", () => {
    renderFrame()
    const bar = screen.getByRole("heading", { level: 1, name: "数字孪生工作区" }).closest(".twin-workspace-status")
    if (bar === null) {
      throw new Error("the bar above the scene is not there")
    }
    const text = bar.textContent ?? ""
    expect(text).toContain("滨江科创园")
    expect(text).toContain("滨河园区")
    expect(text).toContain("run-1")
    expect(text).toContain("00:12.5 / 01:00.0")
    expect(text).toContain("Python 引擎")
    expect(text).toContain("作业 1/2 · 推理槽位 —/1")
    expect(text).toContain("仿真运行中")
    expect(text).toContain("数字由引擎算出。")
    // The place is chosen in the bar.
    expect(within(bar as HTMLElement).getByRole("combobox", { name: "场所" })).toBeDefined()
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
          panels={PAGES}
        />
      </Inside>,
    )
    const bar = screen.getByRole("heading", { level: 1, name: "数字孪生工作区" }).closest(".twin-workspace-status")
    const text = bar?.textContent ?? ""
    expect(text).toContain("未运行")
    expect(text).toContain("主机—")
    expect(text).toContain("引擎—")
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
          panels={PAGES}
        />
      </Inside>
    )
    /** The state words the bar shows, among the ones it can show. */
    const words = (): string[] => {
      const bar = screen.getByRole("heading", { level: 1, name: "数字孪生工作区" }).closest(".twin-workspace-status") as HTMLElement
      return ["计算中", "已暂停", "仿真运行中", "未运行"].filter((word) => within(bar).queryByText(word) !== null)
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

  it("carries the stylesheet that lays the screen out: the scene fills the room, and a narrow window stacks the panels below it", async () => {
    const specifier = ["node", "fs"].join(":")
    const fs = (await import(specifier)) as { readFileSync(path: string, encoding: string): string }
    const css = fs.readFileSync("src/twin/workspace/workspace.css", "utf8")
    expect(css).toMatch(/\.twin-workspace-stage\s*\{[^}]*grid-area:\s*stage/)
    expect(css).toMatch(/\.twin-workspace-dock\s*\{[^}]*grid-area:\s*dock/)
    expect(css).toMatch(/\.twin-workspace-dock-page\[hidden\]\s*\{[^}]*display:\s*none/)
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
