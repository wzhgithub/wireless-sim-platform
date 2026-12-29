/**
 * What sits over a viewport and works it (features 8, 11 and 12): the four named views with the
 * keys that take the viewport to them, a compass that reads where the camera is looking, the
 * buttons that zoom, reset and go full screen, the second small view and the way to swap it with
 * the main one, and the choice of the plan where three dimensions are not wanted.
 *
 * Every control is reached by its name, so that the keyboard and a test take the same way as a
 * pointer.
 *
 * The controls are drawn as the reference page draws its own, on the console's own values
 * (ADR-0014): pills of glass — the panel's white, nine parts solid, blurred through to the scene
 * under them, set off by a hairline and a soft shadow — each gathered where it does its work. The
 * compass stands at the top left and the named views under it, so that the top right is left to
 * the small view; the tools that work the view stand at the bottom right.
 */

import { ArrowLeftRight, Compass, Maximize, Minimize, Minus, PictureInPicture2, Plus, RotateCcw } from "lucide-react"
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

/** A pill of glass over the scene: nearly white, blurred through to what is under it, with corners of 11px. */
const GLASS = "rounded-tile border border-card/75 bg-card/95 p-1 shadow-tile backdrop-blur-[9px]"

/** A control in a pill of glass: 32px high, with corners of 7px, as the reference page's own. */
const GLASS_BUTTON = "rounded-tag text-[13px] text-foreground hover:bg-accent hover:text-accent-foreground"

/** The controls that work a viewport. */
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
        className="pointer-events-none absolute left-3 top-3 flex items-center gap-1.5 rounded-tile border border-card/75 bg-card/95 px-2.5 py-1 text-xs leading-5 text-foreground shadow-tile backdrop-blur-[9px]"
      >
        <Compass aria-hidden="true" className="size-4" style={{ transform: `rotate(${-azimuthDeg}deg)` }} />
        {Math.round(azimuthDeg)}°
      </output>
      <div
        role="toolbar"
        aria-label="视图控制"
        aria-orientation="vertical"
        className={cn("absolute left-3 top-12 flex flex-col gap-0.5", GLASS, className)}
      >
        {CAMERA_PRESETS.map((preset) => (
          <Button key={preset.id} variant="ghost" size="sm" className={cn("justify-start", GLASS_BUTTON)} onClick={() => onPreset(preset.id)}>
            {preset.label}
            {preset.key !== "" && <kbd className="ml-1 font-mono text-[11px] leading-4 text-muted-foreground">{preset.key}</kbd>}
          </Button>
        ))}
      </div>
      <div role="toolbar" aria-label="视图工具" aria-orientation="vertical" className="absolute bottom-10 right-3 flex flex-col items-end gap-2">
        <div className={cn("flex items-center gap-0.5", GLASS)}>
          <Button variant="ghost" size="sm" aria-pressed={pipShown} className={GLASS_BUTTON} onClick={onTogglePip}>
            <PictureInPicture2 />
            {pipShown ? "关闭小窗" : "显示小窗"}
          </Button>
          {pipShown && (
            <Button variant="ghost" size="sm" className={GLASS_BUTTON} onClick={onSwapPip}>
              <ArrowLeftRight />
              主视角与小窗互换
            </Button>
          )}
        </div>
        <div className={cn("flex items-center gap-0.5", GLASS)}>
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
        <div className={cn("px-2.5 py-2", GLASS)}>
          <CheckField label="二维兼容模式" checked={compat} onChange={onToggleCompat} />
        </div>
      </div>
    </>
  )
}
