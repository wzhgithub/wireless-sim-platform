/**
 * The bar that works the playback of a run (features 40–45, 67 and 70): play and pause, a step
 * of one window on and back, the speed from a quarter to fifteen times, a return to the first
 * window, a loop at the end, the run's own time on a clock, the timeline with the run's events
 * shaded on its rail and anchored under it, and — once a node's detail is open — a step of one
 * slot through that detail.
 *
 * A playback starts by itself and starts over at its end unless the person says otherwise, so
 * the bar opens on a run already playing and with its loop ticked.
 *
 * The bar works a playback through {@link PlaybackBarControls}, the few things it shows and the
 * few things it can ask of it. A page's keys do the same: the line of guidance under the bar
 * names them.
 */

import { Pause, Play, SkipBack, StepBack, StepForward } from "lucide-react"
import type { ReactElement } from "react"
import { cn } from "../../lib/utils"
import { Button, CheckField, LabeledField, SelectBox } from "../../ui/kit"
import type { PlaybackDetailResponseJson, PlaybackEventMarkerJson, PlaybackMetaJson } from "../api/types"
import { HintBar } from "../shared/HintBar"
import type { FrameStoreStatus } from "./frameStore"
import { PLAYBACK_SPEEDS } from "./PlaybackEngine"
import type { PlaybackSpeed } from "./PlaybackEngine"
import { formatSlotTime, SimClock } from "./SimClock"
import { TimelineScrubber } from "./TimelineScrubber"

/** What the bar shows of a playback, and what it can ask of it. */
export interface PlaybackBarControls {
  readonly status: FrameStoreStatus
  readonly playing: boolean
  /** The playhead is waiting for the window it has come to. */
  readonly buffering: boolean
  readonly speed: PlaybackSpeed
  readonly loop: boolean
  readonly simTimeS: number
  readonly durationS: number
  readonly windowS: number
  readonly meta: PlaybackMetaJson | null
  /** The detail of the chosen node in the window at the playhead, once it has been read. */
  readonly detail: PlaybackDetailResponseJson | null
  readonly slotIndex: number
  readonly slotTimeS: number
  play(): void
  pause(): void
  setSpeed(speed: PlaybackSpeed): void
  setLoop(loop: boolean): void
  seek(timeS: number): void
  /** Puts the playhead at the very event the run's timeline marks; given where the playback knows of its events. */
  seekToEvent?(event: PlaybackEventMarkerJson | null): void
  restart(): void
  stepWindow(delta: 1 | -1): void
  stepSlot(delta: 1 | -1): void
}

export interface PlaybackBarProps {
  readonly controls: PlaybackBarControls
  /** The numbers on the page are an estimate, shown while the engine recomputes. */
  readonly estimating?: boolean
  /** Opens the panel of the chosen node's slots and packets; offered when the page gives it. */
  readonly onOpenDetail?: () => void
  /**
   * Drawn as the bar that floats over a scene: its first line and its timeline alone, on the
   * frosted ground the Twin Workspace gives it; what the bar says below them — the length of a
   * window, the stepping through a node's detail, the keys — is then drawn by {@link PlaybackDetails}
   * wherever the page keeps them.
   */
  readonly compact?: boolean
  readonly className?: string
}

/** How a speed reads: the multiple of the speed the run was made at. */
const speedLabel = (speed: PlaybackSpeed): string => `${speed}×`

/** The keys that work the playback wherever the person is not typing. */
export const PLAYBACK_KEYS_HINT = "空格 播放 / 暂停 · ← → 单步一个窗口（100 ms）· 1–4 切换视角 · Esc 回到总览并取消选择"

/** The bar that works the playback of a run. */
export function PlaybackBar({ controls, onOpenDetail, compact = false, className }: PlaybackBarProps): ReactElement {
  const { playing, speed, loop, simTimeS, durationS, windowS, meta } = controls
  return (
    <div
      className={cn(
        "flex min-w-0 flex-col",
        compact ? "gap-2" : "gap-3 rounded-xl border border-border bg-card p-4 shadow-card",
        className,
      )}
    >
      <div className={cn("flex flex-wrap items-center gap-y-2", compact ? "gap-x-2" : "gap-x-3")}>
        <Button variant="outline" size="icon-sm" aria-label="上一窗口" title="上一个窗口（100 ms）" onClick={() => controls.stepWindow(-1)}>
          <StepBack />
        </Button>
        <Button
          variant="default"
          size={compact ? "sm" : "default"}
          aria-label={playing ? "暂停" : "播放"}
          icon={playing ? <Pause /> : <Play />}
          onClick={() => (playing ? controls.pause() : controls.play())}
        >
          {playing ? "暂停" : "播放"}
        </Button>
        <Button variant="outline" size="icon-sm" aria-label="下一窗口" title="下一个窗口（100 ms）" onClick={() => controls.stepWindow(1)}>
          <StepForward />
        </Button>

        <SimClock simTimeS={simTimeS} durationS={durationS} className={compact ? "border-0 bg-transparent px-1 shadow-none" : undefined} />

        {compact ? (
          // Floating over a scene, the speed is named by its own value; the bar keeps one line.
          <SelectBox aria-label="仿真速度" className="w-20" value={String(speed)} onChange={(event) => controls.setSpeed(Number(event.target.value) as PlaybackSpeed)}>
            {PLAYBACK_SPEEDS.map((choice) => (
              <option key={choice} value={String(choice)}>
                {speedLabel(choice)}
              </option>
            ))}
          </SelectBox>
        ) : (
          <LabeledField label="仿真速度" className="w-28">
            <SelectBox value={String(speed)} onChange={(event) => controls.setSpeed(Number(event.target.value) as PlaybackSpeed)}>
              {PLAYBACK_SPEEDS.map((choice) => (
                <option key={choice} value={String(choice)}>
                  {speedLabel(choice)}
                </option>
              ))}
            </SelectBox>
          </LabeledField>
        )}

        {compact ? (
          <Button variant="ghost" size="icon-sm" aria-label="回到开头" title="回到开头" onClick={() => controls.restart()}>
            <SkipBack />
          </Button>
        ) : (
          <Button variant="ghost" icon={<SkipBack />} onClick={() => controls.restart()}>
            回到开头
          </Button>
        )}
        <CheckField label="循环播放" checked={loop} onChange={(checked) => controls.setLoop(checked)} />
      </div>

      <TimelineScrubber
        simTimeS={simTimeS}
        durationS={durationS}
        windowS={windowS}
        events={meta?.events ?? []}
        onSeek={(timeS) => controls.seek(timeS)}
        onSeekToEvent={controls.seekToEvent === undefined ? undefined : (event) => controls.seekToEvent?.(event)}
      />

      {compact ? null : <PlaybackDetails controls={controls} onOpenDetail={onOpenDetail} />}
    </div>
  )
}

/** What the bar says below its timeline: the length of a window, the way into a node's detail and the stepping through it, and the keys. */
export function PlaybackDetails({ controls, onOpenDetail }: Pick<PlaybackBarProps, "controls" | "onOpenDetail">): ReactElement {
  const { windowS, meta, detail, slotTimeS } = controls
  const slotStepping = detail !== null
  return (
    <>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
        <span className="text-xs leading-5 text-muted-foreground">
          {windowS > 0 ? `每个窗口 ${Math.round(windowS * 1000)} ms` : ""}
          {meta !== null ? ` · 共 ${meta.frame_count} 个窗口` : ""}
        </span>
        <div className="ml-auto flex flex-wrap items-center gap-2">
          {onOpenDetail !== undefined && (
            <Button variant="outline" size="sm" onClick={onOpenDetail} disabled={detail !== null}>
              打开逐时隙明细
            </Button>
          )}
          <Button
            variant="outline"
            size="sm"
            aria-label="上一时隙（1 ms）"
            disabled={!slotStepping}
            onClick={() => controls.stepSlot(-1)}
          >
            <StepBack />
            上一时隙
          </Button>
          <Button
            variant="outline"
            size="sm"
            aria-label="下一时隙（1 ms）"
            disabled={!slotStepping}
            onClick={() => controls.stepSlot(1)}
          >
            <StepForward />
            下一时隙
          </Button>
          {slotStepping && (
            <output role="status" aria-label="时隙" className="font-mono text-xs leading-5 tabular-nums text-muted-foreground">
              时隙 {formatSlotTime(slotTimeS)}
            </output>
          )}
        </div>
      </div>

      <HintBar label="操作提示">{PLAYBACK_KEYS_HINT}</HintBar>
    </>
  )
}
