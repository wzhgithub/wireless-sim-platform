/**
 * The way to add a timed action to a scene's script (feature 47): what happens, to what, and when.
 *
 * An action is one of the four kinds a scene's script knows — a terminal moved, a station switched,
 * interference let in through a jammer, a reading taken — aimed at one node and made at one moment
 * of the run. As everywhere on the workbench it takes effect as it is added, with no dialog in the
 * way:
 *
 * - A station switched or a jammer started is a live edit made at the action's moment. The gateway
 *   writes it into the session's scene as a timed action from then on, and recomputes the run from
 *   the checkpoint before that moment.
 * - A move and a reading are written into the scene's script, and a session is opened on the scene
 *   as it then stands. The gateway applies a scene's timed switches to a run; a move and a reading
 *   are kept in its script, which is what the scene library saves and what a run of the scene is
 *   made from.
 *
 * An action aimed at a station the venue's Live Site owns cannot be added: the gateway would refuse
 * the scene that held it.
 */

import { useState } from "react"
import type { ReactElement } from "react"
import { Button, CheckField, LabeledField, Panel, SelectBox } from "../../ui/kit"
import type { TimelineActionJson } from "../api/types"
import { ACTION_TRACKS } from "./ExperimentTimeline"
import { jammerIdsOf } from "./liveEditModel"
import type { WorkbenchDraft } from "./liveEditModel"
import { NumberField } from "./fields"

/** What a person asks to have added to the scene's script. */
export interface ActionRequest {
  readonly kind: TimelineActionJson["kind"]
  readonly targetId: string
  readonly atS: number
  /** Whether a station is switched on or a jammer started; a move and a reading pay it no mind. */
  readonly on: boolean
  /** The route a move follows; null to move the terminal where it already is. */
  readonly routeId: string | null
  /** What a reading reads. */
  readonly metric: string
}

export interface ActionDirectorProps {
  readonly draft: WorkbenchDraft
  readonly disabled: boolean
  /** How long the run is: an action is never scheduled after it ends. */
  readonly durationS: number
  /** Where the playhead stands: an action's moment starts there. */
  readonly simTimeS: number
  readonly onSchedule: (request: ActionRequest) => void
  /** Drawn inside a drawer that already names it: no heading of its own, under the drawer's. */
  readonly unheaded?: boolean
}

/** The measures a reading can take, by the names the playback knows them. */
const METRICS: readonly (readonly [string, string])[] = [
  ["sinr_db", "信噪比 (sinr_db)"],
  ["rsrp_dbm", "参考信号功率 (rsrp_dbm)"],
  ["queue_depth", "排队深度 (queue_depth)"],
  ["effective_throughput_mbps", "有效吞吐 (effective_throughput_mbps)"],
]

const KIND_WORD: Readonly<Record<TimelineActionJson["kind"], string>> = {
  move: "移动 (move)",
  station_switch: "基站开关 (station_switch)",
  interference: "干扰 (jammer)",
  sample: "采样 (sample)",
}

/** Which targets an action of a kind may be aimed at: stations for a switch, jammers for interference, every node else. */
function targetsOf(draft: WorkbenchDraft, kind: TimelineActionJson["kind"]): readonly string[] {
  if (kind === "interference") {
    return jammerIdsOf(draft)
  }
  if (kind === "station_switch") {
    return draft.stationIds.filter((nodeId) => !draft.lockedNodeIds.includes(nodeId))
  }
  return [...draft.stationIds, ...draft.terminalIds].filter((nodeId) => !draft.lockedNodeIds.includes(nodeId))
}

/** The way to add a timed action to the scene's script. */
export function ActionDirector({ draft, disabled, durationS, simTimeS, onSchedule, unheaded = false }: ActionDirectorProps): ReactElement {
  const [kind, setKind] = useState<TimelineActionJson["kind"]>("station_switch")
  const [chosen, setChosen] = useState<string | null>(null)
  const [on, setOn] = useState(true)
  const [routeId, setRouteId] = useState<string>("")
  const [metric, setMetric] = useState<string>("sinr_db")
  /** The moment written in the field; null while it is the playhead's. */
  const [moment, setMoment] = useState<number | null>(null)
  const atS = Math.min(durationS, Math.max(0, moment ?? simTimeS))
  const targets = targetsOf(draft, kind)
  const target = targets.find((nodeId) => nodeId === chosen) ?? targets[0] ?? null
  const routes = draft.venue.routes
  const route = routes.find((item) => item.route_id === routeId) ?? routes[0] ?? null
  const switches = kind === "station_switch" || kind === "interference"

  return (
    <Panel label="动作导演" unheaded={unheaded} description={unheaded ? undefined : "为场景的脚本加入一个定时动作：选类型、目标和时刻，加入后立即生效。"}>
      <div className="flex min-w-0 flex-col gap-3">
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <LabeledField label="动作类型">
            <SelectBox value={kind} disabled={disabled} onChange={(event) => setKind(event.target.value as TimelineActionJson["kind"])}>
              {ACTION_TRACKS.map(([candidate]) => (
                <option key={candidate} value={candidate}>
                  {KIND_WORD[candidate]}
                </option>
              ))}
            </SelectBox>
          </LabeledField>
          <LabeledField label="目标">
            <SelectBox value={target ?? ""} disabled={disabled || target === null} onChange={(event) => setChosen(event.target.value)}>
              {targets.map((nodeId) => (
                <option key={nodeId} value={nodeId}>
                  {nodeId}
                </option>
              ))}
            </SelectBox>
          </LabeledField>
        </div>
        {target === null && (
          <p className="text-sm text-muted-foreground">
            {kind === "interference"
              ? "这个场景没有干扰机，没有可以开启或关闭的干扰源。"
              : "这个场景没有可以作为目标的节点。"}
          </p>
        )}
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <NumberField
            label="动作时刻 (s)"
            value={Number(atS.toFixed(1))}
            step={0.5}
            disabled={disabled}
            hint={`默认是播放头现在所在的 ${simTimeS.toFixed(1)} s；运行时长 ${durationS.toFixed(1)} s。`}
            onCommit={(value) => setMoment(Math.min(durationS, Math.max(0, value)))}
          />
          {switches ? (
            <div className="flex items-end pb-2">
              <CheckField label="开启" checked={on} disabled={disabled} onChange={setOn} />
            </div>
          ) : kind === "move" ? (
            <LabeledField label="路线">
              <SelectBox value={route?.route_id ?? ""} disabled={disabled} onChange={(event) => setRouteId(event.target.value)}>
                {routes.map((item) => (
                  <option key={item.route_id} value={item.route_id}>
                    {item.name === "" ? item.route_id : item.name}
                  </option>
                ))}
              </SelectBox>
            </LabeledField>
          ) : (
            <LabeledField label="采样指标">
              <SelectBox value={metric} disabled={disabled} onChange={(event) => setMetric(event.target.value)}>
                {METRICS.map(([value, word]) => (
                  <option key={value} value={value}>
                    {word}
                  </option>
                ))}
              </SelectBox>
            </LabeledField>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Button
            variant="outline"
            size="sm"
            disabled={disabled || target === null}
            onClick={() => {
              if (target !== null) {
                onSchedule({ kind, targetId: target, atS, on, routeId: route?.route_id ?? null, metric })
              }
            }}
          >
            加入时间轴
          </Button>
          <span className="text-xs leading-5 text-muted-foreground">
            {switches
              ? "开关类动作作为该时刻的改动立即生效：先按估算显示，再由引擎从该时刻之前的断点精确重算。"
              : "移动与采样写入场景的脚本（timeline_actions），工作台随后按新的脚本重新开会话并精确计算。"}
          </span>
        </div>
      </div>
    </Panel>
  )
}
