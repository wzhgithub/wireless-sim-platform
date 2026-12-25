/**
 * The scene's script on one track for each kind of action (feature 46): every timed action of the
 * scene — those it was made with and those the session's edits added — laid along the run's time,
 * so that what happens when can be read at a glance.
 *
 * There is a track for each of the four kinds a scene's script knows: a move, a station switched,
 * interference let in, and a reading taken. An action is a block on its track at its moment, and
 * names what it is aimed at. The playhead is a line across all the tracks, and choosing an action
 * carries the playhead to its moment.
 *
 * Nothing here changes the scene: the timeline shows the script as it stands. An action is added
 * by the Action Director.
 */

import type { ReactElement } from "react"
import type { TimelineActionJson } from "../api/types"
import type { WorkbenchDraft } from "./liveEditModel"

export interface ExperimentTimelineProps {
  readonly draft: WorkbenchDraft
  /** How long the run is, in seconds. */
  readonly durationS: number
  readonly simTimeS: number
  /** Carries the playhead to a moment of the run. */
  readonly onSeek: (timeS: number) => void
}

/** The four kinds of a scene's script, each with the name of its track. */
export const ACTION_TRACKS: readonly (readonly [TimelineActionJson["kind"], string])[] = [
  ["move", "移动"],
  ["station_switch", "基站开关"],
  ["interference", "干扰"],
  ["sample", "采样"],
]

/** What an action of a script carries, when it carries anything: one that reached the page without its parameters says nothing. */
function paramsOf(action: TimelineActionJson): Readonly<Record<string, unknown>> {
  return action.params ?? {}
}

/** What an action does, in a few words: where a terminal is moved, whether a station is switched on or off. */
export function actionWord(action: TimelineActionJson): string {
  const params = paramsOf(action)
  if (action.kind === "station_switch") {
    return params["on"] === false ? "关闭" : "开启"
  }
  if (action.kind === "interference") {
    const jammer = params["jammer_id"]
    return params["on"] === false ? `关闭干扰机 ${String(jammer ?? "")}`.trim() : `开启干扰机 ${String(jammer ?? "")}`.trim()
  }
  if (action.kind === "move") {
    const route = params["route_id"]
    return route === undefined ? "移动" : `沿路线 ${String(route)} 移动`
  }
  const metric = params["metric"]
  return metric === undefined ? "采样" : `采样 ${String(metric)}`
}

/** The scene's script, one track for each kind of action, with the playhead across them. */
export function ExperimentTimeline({ draft, durationS, simTimeS, onSeek }: ExperimentTimelineProps): ReactElement {
  const span = Math.max(durationS, 1e-9)
  const share = (atS: number): `${number}%` => `${Math.min(100, Math.max(0, (atS / span) * 100))}%`
  const actionsOf = (kind: TimelineActionJson["kind"]): readonly TimelineActionJson[] =>
    draft.timeline.filter((action) => action.kind === kind && !draft.lockedNodeIds.includes(action.target_id))
  const count = draft.timeline.length

  return (
    <div role="group" aria-label="实验时间轴" className="flex min-w-0 flex-col gap-2" data-action-count={count}>
      {count === 0 && <p className="text-sm text-muted-foreground">这个场景的脚本里还没有定时动作；在「动作导演」里加入一个。</p>}
      {ACTION_TRACKS.map(([kind, word]) => (
        <div key={kind} className="grid grid-cols-[5.5rem_minmax(0,1fr)] items-center gap-2">
          <span className="text-xs leading-5 text-muted-foreground">{word}</span>
          <ol
            aria-label={`轨道：${word}`}
            className="relative m-0 h-8 list-none rounded-md border border-border bg-muted/40 p-0"
            data-action-kind={kind}
          >
            {actionsOf(kind).map((action) => (
              <li key={action.action_id} data-action-id={action.action_id} className="absolute top-1" style={{ left: share(action.at_s) }}>
                <button
                  type="button"
                  aria-label={`${word}：${actionWord(action)} ${action.target_id}，${action.at_s.toFixed(1)} 秒`}
                  onClick={() => onSeek(action.at_s)}
                  className="cursor-pointer max-w-[11rem] truncate rounded border border-border bg-card px-1.5 py-0.5 text-xs leading-5 text-foreground shadow-xs hover:bg-accent"
                >
                  {actionWord(action)} <span className="font-mono">{action.target_id}</span> · {action.at_s.toFixed(1)} s
                </button>
              </li>
            ))}
          </ol>
        </div>
      ))}
      <div className="grid grid-cols-[5.5rem_minmax(0,1fr)] items-center gap-2">
        <span className="text-xs leading-5 text-muted-foreground">播放头</span>
        <div className="relative h-4 rounded-md border border-border bg-muted/40">
          <span
            data-playhead-at={simTimeS}
            aria-hidden="true"
            className="absolute top-[-0.25rem] h-5 w-0.5 rounded-full bg-[var(--ring)]"
            style={{ left: share(simTimeS) }}
          />
        </div>
      </div>
      <p className="text-xs leading-5 text-muted-foreground">
        0 s — {durationS.toFixed(1)} s；播放头在 {simTimeS.toFixed(1)} s。点击一个动作可把播放头移到它的时刻。
      </p>
    </div>
  )
}
