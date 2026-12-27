/**
 * The one screen of the Twin Workspace (ADR-0014, "one place, one screen"): the bar above it, the
 * scene filling the room, the controls that float over the scene, the panel docked at the right
 * with its pages, the timeline docked under the scene, and the drawers that open over the scene.
 *
 * The frame lays these out and keeps nothing of the twin itself: a mode of the workspace — the
 * opening view of a place, a session being edited, a run being played — hands it what to draw in
 * each room. Below 760 pixels of width the scene stands above and the panels below, as the
 * reference page does.
 *
 * The panel's pages are tabs: one is chosen at a time, and the others stay mounted and hidden, so
 * that what a person left in a page is there when they come back to it. The numbers of the scene
 * stand above the tabs, in reach whatever page is open.
 */

import { createContext, useContext, useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from "react"
import type { RefObject } from "react"
import { createPortal } from "react-dom"
import type { ReactElement, ReactNode } from "react"
import { cn } from "../../lib/utils"
import { ConsoleBarContext } from "../../layout/consoleBar"
import { WHOLE_ROOM } from "../viewport3d/TwinScene3D"
import type { RoomInsets } from "../viewport3d/TwinScene3D"
import { TerminologySwitcher } from "../terminology/TerminologySwitcher"
import type { TwinStatusProps } from "./TwinStatusBar"
import { TwinSimplification, TwinStatusBar, TwinStatusLine } from "./TwinStatusBar"
import { WORKSPACE_TITLE } from "./TwinStatusBar"

/** The pages of the panel docked at the right. */
export const WORKSPACE_TABS = [
  { id: "overview", label: "概览" },
  { id: "stations", label: "基站" },
  { id: "terminals", label: "终端" },
  { id: "experiments", label: "实验" },
  { id: "data", label: "数据" },
] as const

export type WorkspaceTab = (typeof WORKSPACE_TABS)[number]["id"]

export interface TwinWorkspaceFrameProps {
  /** What the bar above the scene says. */
  readonly status: TwinStatusProps
  /** The scene, which fills the room the dock and the timeline leave. */
  readonly stage: ReactNode
  /** The controls of the view and the layers, floating over the scene at the top left. */
  readonly viewControls?: ReactNode
  /** The playback, floating over the foot of the scene. */
  readonly playback?: ReactNode
  /** The numbers of the scene, above the tabs of the dock. */
  readonly numbers?: ReactNode
  readonly tab: WorkspaceTab
  readonly onTabChange: (tab: WorkspaceTab) => void
  /** How many things a page holds, shown on its tab where it is a count. */
  readonly counts?: Readonly<Partial<Record<WorkspaceTab, number>>>
  /** What each page of the dock holds; a page left out is empty. */
  readonly panels: Readonly<Partial<Record<WorkspaceTab, ReactNode>>>
  /** The timeline docked under the scene. */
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

/**
 * The room the frame's floats leave the scene, in pixels from each of its edges: what the playback
 * bar takes at the foot. The scene keeps the point it looks at inside what is left, so that
 * nothing a person came to see stands under the bar; the controls themselves stay where the
 * reference pages put them.
 */
export const WorkspaceRoomContext = createContext<RoomInsets>(WHOLE_ROOM)

/** What the playback bar floating over the foot of the scene takes of the stage's room, read as either changes. */
function usePlaybackInset(stage: RefObject<HTMLElement | null>, bar: RefObject<HTMLDivElement | null>, shown: boolean): number {
  const [inset, setInset] = useState(0)
  const read = (): void => {
    const room = stage.current
    const float = bar.current
    const next = room !== null && float !== null && room.clientHeight > 0 ? Math.max(0, room.clientHeight - float.offsetTop + 8) : 0
    setInset((current) => (current === next ? current : next))
  }
  useLayoutEffect(() => {
    if (!shown) {
      setInset(0)
      return
    }
    read()
    const room = stage.current
    const float = bar.current
    if (typeof ResizeObserver !== "function" || room === null || float === null) {
      return
    }
    const observer = new ResizeObserver(read)
    observer.observe(room)
    observer.observe(float)
    return () => observer.disconnect()
    // The bar is read as it is shown or hidden; its own size and the room's are read by the observer.
  }, [shown])
  return inset
}

/** The tabs' own keyboard: the arrow keys move from one page to the next, as a tab list does. */
function onTabKeyDown(event: React.KeyboardEvent<HTMLDivElement>, onTabChange: (tab: WorkspaceTab) => void): void {
  const keys: readonly WorkspaceTab[] = WORKSPACE_TABS.map((tab) => tab.id)
  const current = (event.target as HTMLElement).closest<HTMLElement>("[role=tab]")?.dataset.tab
  const at = keys.indexOf(current as WorkspaceTab)
  if (at < 0 || (event.key !== "ArrowRight" && event.key !== "ArrowLeft")) {
    return
  }
  event.preventDefault()
  const step = event.key === "ArrowRight" ? 1 : -1
  const next = keys[(at + step + keys.length) % keys.length] ?? keys[0]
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
  playback,
  numbers,
  tab,
  onTabChange,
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
  // The scene is drawn for the room the playback bar leaves it, as the bar's own size says.
  const stageRef = useRef<HTMLElement | null>(null)
  const playbackRef = useRef<HTMLDivElement | null>(null)
  const taken = usePlaybackInset(stageRef, playbackRef, playback !== undefined)
  const room = useMemo<RoomInsets>(() => ({ ...WHOLE_ROOM, bottom: taken }), [taken])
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
      <div className="twin-workspace-body">
        <section ref={stageRef} aria-label="场景" className="twin-workspace-stage">
          <WorkspaceRoomContext.Provider value={room}>{stage}</WorkspaceRoomContext.Provider>
          {viewControls !== undefined && (
            <div role="toolbar" aria-label="场景上的控件" className="twin-float twin-float-view">
              {viewControls}
            </div>
          )}
          {playback !== undefined && (
            <div ref={playbackRef} className="twin-float twin-float-playback">
              {playback}
            </div>
          )}
          {drawer}
        </section>

        <aside className="twin-workspace-dock" aria-label={labelled}>
          {numbers !== undefined && <div className="twin-workspace-numbers">{numbers}</div>}
          <div
            role="tablist"
            aria-label={labelled}
            className="twin-workspace-dock-tabs"
            onKeyDown={(event) => onTabKeyDown(event, onTabChange)}
          >
            {WORKSPACE_TABS.map((page) => {
              const count = counts?.[page.id]
              return (
                <button
                  key={page.id}
                  type="button"
                  role="tab"
                  id={`${id}-tab-${page.id}`}
                  data-tab={page.id}
                  aria-selected={tab === page.id}
                  aria-controls={`${id}-page-${page.id}`}
                  tabIndex={tab === page.id ? 0 : -1}
                  className="twin-workspace-dock-tab"
                  onClick={() => onTabChange(page.id)}
                >
                  {page.label}
                  {count !== undefined && <span className="count">{count}</span>}
                </button>
              )
            })}
          </div>
          {WORKSPACE_TABS.map((page) => {
            const content = panels[page.id]
            return (
              <div
                key={page.id}
                role="tabpanel"
                id={`${id}-page-${page.id}`}
                aria-labelledby={`${id}-tab-${page.id}`}
                hidden={tab !== page.id}
                className={cn("twin-workspace-dock-page", content === undefined && "flex-1")}
              >
                {content}
              </div>
            )
          })}
        </aside>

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
