/**
 * The one screen of the Twin Workspace (ADR-0014, "one place, one screen"), laid out as the
 * reference page 课题四 lays its own: the bar above it; at the left the scene in a card of its own
 * — the scene filling the card, the controls that float over it on pills of glass, and under the
 * scene what its foot says of the node on screen and the playback; and at the right the panel
 * docked beside it, with its pages. The timeline of the experiment is docked under the scene's card.
 * Below 760 pixels of width the scene stands above and the panels below, as the reference page does.
 *
 * The frame lays these out and keeps nothing of the twin itself: a mode of the workspace — the
 * opening view of a place, a session being edited, a run being played — hands it what to draw in
 * each room. What the page's address asks of the dock — that it stands closed, or open on one of
 * its pages by name — is the frame's to answer, as a link that opens a scene, a run or a place in
 * the console may carry it.
 *
 * The panel's pages are tabs: one is chosen at a time, and the others stay mounted and hidden, so
 * that what a person left in a page is there when they come back to it. The numbers of the scene
 * stand above the tabs, in reach whatever page is open. The monitor of the scene is the first page
 * where a mode brings one; a mode that brings none offers no page of that name.
 */

import { useContext, useEffect, useId, useLayoutEffect, useState } from "react"
import { createPortal } from "react-dom"
import type { ReactElement, ReactNode } from "react"
import { PanelRightClose, PanelRightOpen } from "lucide-react"
import { cn } from "../../lib/utils"
import { ConsoleBarContext } from "../../layout/consoleBar"
import { TerminologySwitcher } from "../terminology/TerminologySwitcher"
import type { WorkspacePanel } from "./workspaceAddress"
import type { TwinStatusProps } from "./TwinStatusBar"
import { TwinSimplification, TwinStatusBar, TwinStatusLine } from "./TwinStatusBar"
import { WORKSPACE_TITLE } from "./TwinStatusBar"

/** The pages of the panel docked at the right, the monitor of the scene first. */
export const WORKSPACE_TABS = [
  { id: "monitor", label: "监测" },
  { id: "overview", label: "概览" },
  { id: "stations", label: "基站" },
  { id: "terminals", label: "终端" },
  { id: "experiments", label: "实验" },
  { id: "data", label: "数据" },
] as const

export type WorkspaceTab = (typeof WORKSPACE_TABS)[number]["id"]

/**
 * The page of the dock that a name the address gives its panel opens. The monitor is a page of its
 * own; the experiment is where a scene is opened to be computed and changed, and the data is where
 * what a run measured is read, so those are the pages a link names when it asks for the panel that
 * edits and the one that analyses. `open` and `collapsed` name no page: they say how the dock stands.
 */
const TAB_OF_PANEL: Readonly<Partial<Record<WorkspacePanel, WorkspaceTab>>> = { monitor: "monitor", edit: "experiments", analysis: "data" }

export interface TwinWorkspaceFrameProps {
  /** What the bar above the scene says. */
  readonly status: TwinStatusProps
  /** The scene, which fills the room the dock and the timeline leave. */
  readonly stage: ReactNode
  /** The controls of the view and the layers, floating over the scene at the top left. */
  readonly viewControls?: ReactNode
  /** What the scene's foot says of the node on screen — the terminal chosen or followed, and what it measures — as a strip under the scene. */
  readonly live?: ReactNode
  /** The playback, docked under the scene beneath its foot; nothing floats of it over the scene. */
  readonly playback?: ReactNode
  /** What stands over the scene, on a pill of glass, while the scene waits or shows a preview of its script. */
  readonly notice?: ReactNode
  /** The numbers of the scene, above the tabs of the dock. */
  readonly numbers?: ReactNode
  readonly tab: WorkspaceTab
  readonly onTabChange: (tab: WorkspaceTab) => void
  /** How the address asks for the dock: open, collapsed, or open on a page by name. Left out, the dock stands as the mode chose it. */
  readonly panel?: WorkspacePanel
  /**
   * Asked whenever a person changes how the dock stands, or leaves the page the address named. Where
   * no one is given, the frame keeps that of the dock itself.
   */
  readonly onPanelChange?: (panel: WorkspacePanel) => void
  /** How many things a page holds, shown on its tab where it is a count. */
  readonly counts?: Readonly<Partial<Record<WorkspaceTab, number>>>
  /** What each page of the dock holds; a page left out is empty. */
  readonly panels: Readonly<Partial<Record<WorkspaceTab, ReactNode>>>
  /** The timeline docked under the scene's card. */
  readonly timeline?: TwinTimelineProps
  /** A drawer open over the scene. */
  readonly drawer?: ReactNode
}

export interface TwinTimelineProps {
  /** What the timeline is of, as its name. */
  readonly title: ReactNode
  /** What it offers beside its name. */
  readonly extra?: ReactNode
  readonly children: ReactNode
}

/** The tabs' own keyboard: the arrow keys move from one page to the next, as a tab list does. */
function onTabKeyDown(event: React.KeyboardEvent<HTMLDivElement>, pages: readonly WorkspaceTab[], onTabChange: (tab: WorkspaceTab) => void): void {
  const current = (event.target as HTMLElement).closest<HTMLElement>("[role=tab]")?.dataset.tab
  const at = pages.indexOf(current as WorkspaceTab)
  if (at < 0 || (event.key !== "ArrowRight" && event.key !== "ArrowLeft")) {
    return
  }
  event.preventDefault()
  const step = event.key === "ArrowRight" ? 1 : -1
  const next = pages[(at + step + pages.length) % pages.length] ?? pages[0]
  if (next !== undefined) {
    onTabChange(next)
    ;(event.currentTarget.querySelector<HTMLElement>(`[data-tab="${next}"]`))?.focus()
  }
}

/** The one screen of the Twin Workspace. */
export function TwinWorkspaceFrame({
  status,
  stage,
  viewControls,
  live,
  playback,
  notice,
  numbers,
  tab,
  onTabChange,
  panel = "open",
  onPanelChange,
  counts,
  panels,
  timeline,
  drawer,
}: TwinWorkspaceFrameProps): ReactElement {
  const id = useId()
  const labelled = `${WORKSPACE_TITLE}面板`
  // The words things are labelled with are chosen once, in the bar above the page. Where the
  // console's own bar is not there — the page mounted on its own — the workspace's bar offers the
  // choice itself, so that it is never offered twice on one screen and never missing.
  const bar = useContext(ConsoleBarContext)
  // The two lines of the bar are the same whoever draws them: in the console, the workspace claims
  // the place of the way to the page in the console's own bar and draws them there; on its own,
  // it draws them as a bar of its own, with the choice of words at their end.
  const { simplification, ...line } = status
  const { claim } = bar
  useEffect(() => {
    claim(true)
    return () => claim(false)
  }, [claim])
  // The place claimed is there after the bar has drawn it; the lines are drawn into it then.
  const [slotElement, setSlotElement] = useState<HTMLDivElement | null>(bar.present ? bar.slot.current : null)
  useLayoutEffect(() => {
    if (bar.present && slotElement === null && bar.slot.current !== null) {
      setSlotElement(bar.slot.current)
    }
  })
  const slot = slotElement ?? bar.slot.current

  // How the dock stands is the address's where a page hands the address's word up, and the dock's
  // own otherwise — starting as the address first asked.
  const [ownPanel, setOwnPanel] = useState<WorkspacePanel>(panel)
  const standing = onPanelChange === undefined ? ownPanel : panel
  const changePanel = (next: WorkspacePanel): void => {
    if (onPanelChange === undefined) {
      setOwnPanel(next)
    } else {
      onPanelChange(next)
    }
  }
  const collapsed = standing === "collapsed"

  // The pages the dock offers — the monitor only where the mode brings one — and the one on screen:
  // the page the address names by the panel it asks for, or the one the mode chose.
  const pages = WORKSPACE_TABS.filter((page) => page.id !== "monitor" || panels.monitor !== undefined).map((page) => page.id)
  const named = TAB_OF_PANEL[standing]
  const asked = named !== undefined && panels[named] !== undefined ? named : undefined
  const shown = asked ?? tab

  return (
    <div className="twin-workspace" aria-label={WORKSPACE_TITLE}>
      {!bar.present && <TwinStatusBar {...status} words={<TerminologySwitcher className="w-44" />} />}
      {bar.present && slot !== null && createPortal(
        <>
          <TwinStatusLine {...line} />
          <TwinSimplification>{simplification}</TwinSimplification>
        </>,
        slot,
      )}
      <div className="twin-workspace-body" data-dock={collapsed ? "collapsed" : "open"}>
        <div className="twin-workspace-scene">
          <section aria-label="场景" className="twin-workspace-stage">
            {stage}
            {viewControls !== undefined && (
              <div role="toolbar" aria-label="场景上的控件" className="twin-float twin-float-view">
                {viewControls}
              </div>
            )}
            {notice !== undefined && <div className="twin-float twin-float-notice">{notice}</div>}
            {collapsed && (
              // The dock being closed, the way to open it stands over the scene at the edge where the dock would be.
              <button type="button" aria-label="展开面板" title="展开面板" className="twin-float twin-dock-open" onClick={() => changePanel("open")}>
                <PanelRightOpen aria-hidden="true" />
              </button>
            )}
            {drawer}
          </section>
          {live !== undefined && <div className="twin-workspace-live">{live}</div>}
          {playback !== undefined && <div className="twin-workspace-transport">{playback}</div>}
        </div>

        {!collapsed && (
          <aside className="twin-workspace-dock" aria-label={labelled}>
            {numbers !== undefined && <div className="twin-workspace-numbers">{numbers}</div>}
            <div className="twin-workspace-dock-head">
              <div role="tablist" aria-label={labelled} className="twin-workspace-dock-tabs" onKeyDown={(event) => onTabKeyDown(event, pages, onTabChange)}>
                {WORKSPACE_TABS.filter((page) => pages.includes(page.id)).map((page) => {
                  const count = counts?.[page.id]
                  return (
                    <button
                      key={page.id}
                      type="button"
                      role="tab"
                      id={`${id}-tab-${page.id}`}
                      data-tab={page.id}
                      aria-selected={shown === page.id}
                      aria-controls={`${id}-page-${page.id}`}
                      tabIndex={shown === page.id ? 0 : -1}
                      className="twin-workspace-dock-tab"
                      onClick={() => {
                        onTabChange(page.id)
                        // A page chosen by hand is the mode's own again: the address no longer names one.
                        if (asked !== undefined) {
                          changePanel("open")
                        }
                      }}
                    >
                      {page.label}
                      {count !== undefined && <span className="count">{count}</span>}
                    </button>
                  )
                })}
              </div>
              <button type="button" aria-label="收起面板" title="收起面板" className="twin-dock-close" onClick={() => changePanel("collapsed")}>
                <PanelRightClose aria-hidden="true" />
              </button>
            </div>
            {WORKSPACE_TABS.filter((page) => pages.includes(page.id)).map((page) => {
              const content = panels[page.id]
              return (
                <div
                  key={page.id}
                  role="tabpanel"
                  id={`${id}-page-${page.id}`}
                  aria-labelledby={`${id}-tab-${page.id}`}
                  hidden={shown !== page.id}
                  className={cn("twin-workspace-dock-page", content === undefined && "flex-1")}
                >
                  {content}
                </div>
              )
            })}
          </aside>
        )}

        {timeline !== undefined && (
          <section aria-label="时间轴" className="twin-workspace-timeline">
            <div className="twin-timeline-head">
              <span className="name">{timeline.title}</span>
              {timeline.extra}
            </div>
            {timeline.children}
          </section>
        )}
      </div>
    </div>
  )
}

export { WORKSPACE_TITLE }
