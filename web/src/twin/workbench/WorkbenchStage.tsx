/**
 * The place a session's run is made in, with the playhead moved along the run: the view of the
 * workbench (features 1, 2, 7 and 40–45).
 *
 * The place is drawn in three dimensions where the browser can, or as a plan — and the person
 * chooses. The plan is where the workbench's own layers are drawn (a coverage field's colours, the
 * handles of an editor), in the venue's own metres, as children of the viewport; nothing in the
 * viewport itself needed to change for them. The page keeps how the plan is viewed, so that its
 * layers can tell metres from pixels.
 */

import type { ReactElement, ReactNode } from "react"
import type { TwinScene } from "../shared/twinScene"
import { PlaybackBar } from "../playback/PlaybackBar"
import type { PlaybackController } from "../playback/usePlaybackController"
import { useCameraControls } from "../viewport3d/cameraControls"
import { Viewport3D } from "../viewport3d/Viewport3D"
import { knowsWebGL } from "../viewport3d/webgl"
import type { GroundPointer } from "../viewport2d/Viewport2D"
import { Viewport2D } from "../viewport2d/Viewport2D"
import type { PlanView } from "../viewport2d/projection"

export type StageMode = "3d" | "plan"

export interface WorkbenchStageProps {
  readonly scene: TwinScene
  readonly basemapUri: string | null
  readonly playback: PlaybackController | null
  readonly selectedNodeId: string | null
  readonly onSelect: (nodeId: string | null) => void
  readonly mode: StageMode
  readonly onModeChange: (mode: StageMode) => void
  /** How the plan is viewed; null until the person moves it, when the viewport shows the whole place. */
  readonly view: PlanView | null
  readonly onViewChange: (view: PlanView) => void
  /** Tells the page where the pointer is on the ground of the plan. */
  readonly onGroundPointer?: (pointer: GroundPointer) => void
  /** The page's own layers over the plan, in the venue's metres. */
  readonly children?: ReactNode
}

/** Whether a browser can draw the place in three dimensions. */
export const canDraw3D = (): boolean => knowsWebGL()

/** The place of a run, in three dimensions or as a plan, and the bar that moves the playhead. */
export function WorkbenchStage({
  scene,
  basemapUri,
  playback,
  selectedNodeId,
  onSelect,
  mode,
  onModeChange,
  view,
  onViewChange,
  onGroundPointer,
  children,
}: WorkbenchStageProps): ReactElement {
  const camera = useCameraControls(selectedNodeId)

  const changeMode = (next: StageMode): void => {
    onModeChange(next)
    // The other view starts from the whole place.
    camera.reset()
  }

  return (
    <div className="workbench-stage flex min-w-0 flex-col gap-3">
      <div role="group" aria-label="视图方式" className="flex flex-wrap items-center gap-2">
        {(["3d", "plan"] as const).map((candidate) => (
          <button
            key={candidate}
            type="button"
            aria-pressed={mode === candidate}
            onClick={() => changeMode(candidate)}
            className="cursor-pointer rounded-md border border-border bg-card px-2.5 py-1 text-sm text-foreground transition-colors hover:bg-accent aria-[pressed=true]:border-ring aria-[pressed=true]:bg-link-soft aria-[pressed=true]:font-medium"
          >
            {candidate === "3d" ? "三维场景" : "二维平面"}
          </button>
        ))}
        <span className="text-xs leading-5 text-muted-foreground">
          {mode === "plan"
            ? "拖动平移，滚轮缩放，点击节点查看详情；拖动终端的圆环可移动它。"
            : "拖动旋转视角，右键拖动平移，滚轮缩放，点击节点查看详情；编辑在二维平面上进行。"}
        </span>
      </div>
      <div className="workbench-stage-viewport relative">
        {mode === "3d" ? (
          <Viewport3D
            scene={scene}
            selectedNodeId={selectedNodeId}
            onSelect={onSelect}
            camera={camera}
            basemapUri={basemapUri}
            className="h-[28rem]"
          />
        ) : (
          <Viewport2D
            scene={scene}
            selectedNodeId={selectedNodeId}
            onSelect={onSelect}
            view={view ?? undefined}
            onViewChange={onViewChange}
            cameraRequest={camera.order}
            followedNodeId={camera.followedNodeId}
            basemapUri={basemapUri}
            onGroundPointer={onGroundPointer}
            className="h-[28rem]"
          >
            {children}
          </Viewport2D>
        )}
        {playback !== null && <PlaybackBar controls={playback} />}
      </div>
    </div>
  )
}
