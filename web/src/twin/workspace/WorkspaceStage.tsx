/**
 * The stage of the Twin Workspace: the place drawn in three dimensions where the browser can, or
 * as a plan, filling the room the frame gives it; and the controls of the view and of the layers
 * that float over it at the top left.
 *
 * The stage changes nothing in the viewports (features 1, 2 and 7–18): it gives the one on screen
 * the whole room, the page's camera, and — on the plan — the page's own layers, in the venue's own
 * metres, as children of the viewport. The plan is where a page's editors work (the handles of an
 * obstacle, the catcher of a tool): the switch to the plan is therefore offered wherever a page
 * has something to edit, as the record's Round 4 keeps it.
 */

import { useContext, useEffect } from "react"
import type { ReactElement, ReactNode } from "react"
import { Button, CheckField } from "../../ui/kit"
import type { GroundPointer } from "../viewport2d/Viewport2D"
import { Viewport2D } from "../viewport2d/Viewport2D"
import type { PlanView } from "../viewport2d/projection"
import { Viewport3D } from "../viewport3d/Viewport3D"
import type { CoverageOverlaySpec } from "../viewport3d/coverageOverlay"
import type { CameraControls } from "../viewport3d/cameraControls"
import { WorkspaceRoomContext } from "./TwinWorkspaceFrame"
import { CAMERA_PRESETS } from "../shared/cameraPresets"
import type { CameraPresetId } from "../shared/cameraPresets"
import type { TwinScene } from "../shared/twinScene"
import { canDraw3D } from "../workbench/WorkbenchStage"
import type { StageMode } from "../workbench/WorkbenchStage"

export interface WorkspaceStageProps {
  readonly scene: TwinScene
  readonly selectedNodeId: string | null
  readonly onSelect: (nodeId: string | null) => void
  readonly camera: CameraControls
  readonly mode: StageMode
  readonly basemapUri: string | null
  /** How the plan is viewed; null until the person moves it. */
  readonly planView: PlanView | null
  readonly onViewChange: (view: PlanView) => void
  /** Tells the page where the pointer is on the ground of the plan. */
  readonly onGroundPointer?: (pointer: GroundPointer) => void
  /** The page's own layers over the plan, in the venue's metres. */
  readonly children?: ReactNode
  /** What covers the scene while it waits or says it has nothing to show. */
  readonly overlay?: ReactNode
  /** A coverage field laid over the ground of the scene, with its legend; null for none. */
  readonly coverage?: CoverageOverlaySpec | null
  /** Whether the legend of the coverage field stands beside the scene. */
  readonly coverageLegend?: boolean
  /** Whether the dots of traffic run along the access lines; a playback that stands still stills them. */
  readonly trafficFlowing?: boolean
}

/** The place, in three dimensions or as a plan, filling its room. */
export function WorkspaceStage({
  scene,
  selectedNodeId,
  onSelect,
  camera,
  mode,
  basemapUri,
  planView,
  onViewChange,
  onGroundPointer,
  children,
  overlay,
  coverage = null,
  coverageLegend = true,
  trafficFlowing = true,
}: WorkspaceStageProps): ReactElement {
  // The scene is drawn for the room the frame's floats leave it: the playback bar over its foot.
  const room = useContext(WorkspaceRoomContext)
  // The viewport is on screen before the place is read: when the place arrives — or changes for
  // another — the view is taken to the whole of it again, as the viewport itself does for a view
  // asked of it.
  const { reset } = camera
  const place = JSON.stringify(scene.bounds)
  useEffect(() => {
    reset()
  }, [place, reset])
  return (
    <div data-viewport-role="main" className="absolute inset-0">
      {mode === "3d" ? (
        <Viewport3D
          scene={scene}
          selectedNodeId={selectedNodeId}
          onSelect={onSelect}
          camera={camera}
          basemapUri={basemapUri}
          coverage={coverage}
          coverageLegend={coverageLegend}
          trafficFlowing={trafficFlowing}
          insets={room}
          className="h-full w-full"
        />
      ) : (
        <Viewport2D
          scene={scene}
          selectedNodeId={selectedNodeId}
          onSelect={onSelect}
          view={planView ?? undefined}
          onViewChange={onViewChange}
          cameraRequest={camera.order}
          followedNodeId={camera.followedNodeId}
          basemapUri={basemapUri}
          trafficFlowing={trafficFlowing}
          onGroundPointer={onGroundPointer}
          className="h-full w-full rounded-none border-0"
        >
          {children}
        </Viewport2D>
      )}
      {overlay}
    </div>
  )
}

export interface ViewControlsProps {
  readonly mode: StageMode
  readonly onModeChange: (mode: StageMode) => void
  readonly camera: CameraControls
  /**
   * The layers a page draws over the scene or the plan, each with its name and whether it is
   * shown; a layer may belong to the plan alone, where a page's editors work.
   */
  readonly layers?: readonly { readonly id: string; readonly label: string; readonly shown: boolean; readonly onToggle: (shown: boolean) => void; readonly modes?: readonly StageMode[] }[]
  /** What else belongs beside the layers, in the plan: which field is drawn, and its legend. */
  readonly children?: ReactNode
}

/** How a mode of the view is named. */
export const STAGE_MODE_WORD: Readonly<Record<StageMode, string>> = { "3d": "三维场景", plan: "二维平面" }

/** The controls of the view and the layers, floating over the scene. */
export function ViewControls({ mode, onModeChange, camera, layers = [], children }: ViewControlsProps): ReactElement {
  const changeMode = (next: StageMode): void => {
    onModeChange(next)
    // The other view starts from the whole place.
    camera.reset()
  }
  // The layers that belong to the view on screen; the plan's editors are not offered over the scene.
  const offered = layers.filter((layer) => layer.modes === undefined || layer.modes.includes(mode))
  return (
    <div className="flex min-w-0 flex-col gap-1.5">
      <div role="group" aria-label="视图方式" className="flex gap-1 rounded-control bg-muted p-1">
        {(["3d", "plan"] as const).map((candidate) => (
          <button
            key={candidate}
            type="button"
            aria-pressed={mode === candidate}
            onClick={() => changeMode(candidate)}
            className="cursor-pointer rounded-chip px-2.5 py-1 text-field text-foreground transition-colors hover:bg-card/60 aria-[pressed=true]:bg-card aria-[pressed=true]:font-medium aria-[pressed=true]:text-blue-text aria-[pressed=true]:shadow-xs"
          >
            {STAGE_MODE_WORD[candidate]}
          </button>
        ))}
      </div>
      {/* The plan has no controls of its own on the viewport, so the named views are offered here
          for it; in three dimensions the viewport offers them itself. */}
      {mode === "plan" && (
        <div role="group" aria-label="视角" className="flex flex-wrap gap-1">
          {CAMERA_PRESETS.map((preset) => (
            <Button key={preset.id} variant="outline" size="sm" className="bg-card/90" onClick={() => camera.takePreset(preset.id)}>
              {preset.label}
            </Button>
          ))}
        </div>
      )}
      {offered.length > 0 && (
        <div role="group" aria-label="图层" className="flex flex-wrap gap-x-3 gap-y-1 rounded-control bg-card/80 px-2.5 py-1.5">
          {offered.map((layer) => (
            <CheckField key={layer.id} label={layer.label} checked={layer.shown} onChange={layer.onToggle} />
          ))}
        </div>
      )}
      {mode === "plan" && children}
    </div>
  )
}

/** Whether the place can be drawn in three dimensions here. */
export const canShow3D = canDraw3D

export type { CameraPresetId, StageMode }
