/**
 * What sits over a viewport and works it (features 8, 11 and 12): the four named views with the
 * keys that take the viewport to them, a compass that reads where the camera is looking, the
 * buttons that zoom, reset and go full screen, the second small view and the way to swap it with
 * the main one, and the choice of the plan where three dimensions are not wanted.
 *
 * Every control is reached by its name, so that the keyboard and a test take the same way as a
 * pointer.
 */

import { Compass, Maximize, Minimize, Minus, PictureInPicture2, Plus, RotateCcw, ArrowLeftRight } from "lucide-react"
import type { ReactElement } from "react"
import { cn } from "../../lib/utils"
import { Button, CheckField } from "../../ui/kit"
import { CAMERA_PRESETS } from "../shared/cameraPresets"
import type { CameraPresetId } from "../shared/cameraPresets"

export interface ViewportHUDProps {
  /** Where the camera is looking, in degrees clockwise from the place's north. */
  readonly azimuthDeg: number
  /** The plan is drawn instead of the 3D scene. */
  readonly compat: boolean
  readonly pipShown: boolean
  readonly onPreset: (preset: CameraPresetId) => void
  readonly onZoom: (factor: number) => void
  readonly onReset: () => void
  readonly onTogglePip: () => void
  readonly onSwapPip: () => void
  readonly onToggleCompat: (compat: boolean) => void
  readonly fullscreen: boolean
  readonly onToggleFullscreen: () => void
  readonly className?: string
}

/** The controls that work a viewport, laid over its top-right corner and the compass over its top-left. */
export function ViewportHUD({
  azimuthDeg,
  compat,
  pipShown,
  onPreset,
  onZoom,
  onReset,
  onTogglePip,
  onSwapPip,
  onToggleCompat,
  fullscreen,
  onToggleFullscreen,
  className,
}: ViewportHUDProps): ReactElement {
  return (
    <>
      <output
        aria-label="指南针"
        className="pointer-events-none absolute top-2 left-3 flex items-center gap-1.5 rounded-md bg-card/85 px-2 py-1 text-xs leading-5 text-muted-foreground"
      >
        <Compass aria-hidden="true" className="size-4" style={{ transform: `rotate(${-azimuthDeg}deg)` }} />
        {Math.round(azimuthDeg)}°
      </output>
      <div
        role="toolbar"
        aria-label="视图控制"
        aria-orientation="vertical"
        className={cn("absolute top-2 right-2 flex flex-col items-end gap-2", className)}
      >
        <div className="flex flex-col gap-1 rounded-lg border border-border bg-card/90 p-1 shadow-card">
          {CAMERA_PRESETS.map((preset) => (
            <Button
              key={preset.id}
              variant="ghost"
              size="sm"
              className="justify-start"
              onClick={() => onPreset(preset.id)}
            >
              {preset.label}
              {preset.key !== "" && <kbd className="ml-1 font-mono text-[11px] leading-4 text-muted-foreground">{preset.key}</kbd>}
            </Button>
          ))}
        </div>
        <div className="flex gap-1 rounded-lg border border-border bg-card/90 p-1 shadow-card">
          <Button variant="ghost" size="icon-sm" aria-label="放大" onClick={() => onZoom(1.25)}>
            <Plus />
          </Button>
          <Button variant="ghost" size="icon-sm" aria-label="缩小" onClick={() => onZoom(1 / 1.25)}>
            <Minus />
          </Button>
          <Button variant="ghost" size="icon-sm" aria-label="复位视角" onClick={onReset}>
            <RotateCcw />
          </Button>
          <Button
            variant="ghost"
            size="icon-sm"
            aria-label={fullscreen ? "退出全屏" : "全屏"}
            aria-pressed={fullscreen}
            onClick={onToggleFullscreen}
          >
            {fullscreen ? <Minimize /> : <Maximize />}
          </Button>
        </div>
        <div className="flex gap-1 rounded-lg border border-border bg-card/90 p-1 shadow-card">
          <Button
            variant="ghost"
            size="sm"
            aria-pressed={pipShown}
            onClick={onTogglePip}
          >
            <PictureInPicture2 />
            {pipShown ? "关闭小窗" : "显示小窗"}
          </Button>
          {pipShown && (
            <Button variant="ghost" size="sm" onClick={onSwapPip}>
              <ArrowLeftRight />
              主视角与小窗互换
            </Button>
          )}
        </div>
        <div className="rounded-lg border border-border bg-card/90 p-2 shadow-card">
          <CheckField label="二维兼容模式" checked={compat} onChange={onToggleCompat} />
        </div>
      </div>
    </>
  )
}
