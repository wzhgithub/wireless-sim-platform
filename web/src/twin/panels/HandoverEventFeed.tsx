/**
 * The Cell Handovers of a run, as a feed (feature 35): each handover on the run's timeline with
 * the terminal that handed over, the station it left and the one it joined. A row is the way to
 * the moment it happened: choosing it takes the playhead there and chooses the terminal.
 *
 * Which station a terminal left and joined is known where the window of the handover has been
 * read; a handover further off is listed by its moment and its terminal until the playhead
 * comes near it.
 */

import type { ReactElement } from "react"
import { EmptyState, Panel } from "../../ui/kit"
import type { HandoverEventRecordJson, PlaybackEventMarkerJson } from "../api/types"
import { formatSimClock } from "../playback/SimClock"

export interface HandoverEventFeedProps {
  /** The moments the run's timeline marks as handovers. */
  readonly markers: readonly PlaybackEventMarkerJson[]
  /** The handovers in the window at the playhead, which name the stations joined and left. */
  readonly inWindow: readonly HandoverEventRecordJson[]
  readonly simTimeS: number
  /** Takes the playhead to a handover and chooses its terminal. */
  readonly onJump: (timeS: number, nodeId: string | null) => void
  readonly className?: string
}

/** The handover the playhead's window holds for the terminal a marker names, if it holds one. */
export function handoverOfMarker(marker: PlaybackEventMarkerJson, inWindow: readonly HandoverEventRecordJson[]): HandoverEventRecordJson | null {
  return inWindow.find((handover) => handover.node_id === marker.node_id) ?? null
}

/** The feed of a run's Cell Handovers. */
export function HandoverEventFeed({ markers, inWindow, simTimeS, onJump, className }: HandoverEventFeedProps): ReactElement {
  const handovers = markers.filter((marker) => marker.kind === "handover")
  return (
    <Panel label="小区切换" description="点击一条切换，播放头跳到它发生的时刻，并选中这个终端。" className={className} flush>
      {handovers.length === 0 ? (
          <div className="p-5">
            <EmptyState title="本次运行没有小区切换。" />
          </div>
        ) : (
          <ol className="divide-y divide-border">
            {handovers.map((marker, index) => {
              const handover = handoverOfMarker(marker, inWindow)
              return (
                <li key={`${marker.sim_time_s}-${index}`} className="flex flex-wrap items-center gap-x-3 gap-y-1 px-5 py-2.5 text-sm leading-5">
                  <button
                    type="button"
                    aria-label={`跳到 ${formatSimClock(marker.sim_time_s)}`}
                    className="cursor-pointer rounded-md bg-muted px-2 py-0.5 font-mono text-xs leading-5 tabular-nums text-foreground hover:bg-accent"
                    onClick={() => onJump(marker.sim_time_s, marker.node_id)}
                  >
                    {formatSimClock(marker.sim_time_s)}
                  </button>
                  <span className="font-mono text-xs leading-5 text-foreground">{marker.node_id ?? "—"}</span>
                  <span className="text-muted-foreground">
                    {handover === null
                      ? marker.label
                      : `${handover.previous_station_id ?? "无"} → ${handover.target_station_id}${
                          handover.reason === "" ? "" : ` · ${handover.reason}`
                        }`}
                  </span>
                  <span className="ml-auto text-xs leading-5 text-muted-foreground">{simTimeS >= marker.sim_time_s ? "已到" : "未到"}</span>
                </li>
              )
            })}
          </ol>
        )}
    </Panel>
  )
}
