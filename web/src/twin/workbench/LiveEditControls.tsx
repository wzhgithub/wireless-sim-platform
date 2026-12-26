/**
 * The controls that change a scene while it runs (features 36–39): whether each Base Station is
 * in service, the parameters of its Radio Interfaces, and the parameters an experiment varies.
 *
 * Every control takes effect as it is used. Nothing asks whether the person is sure: the change
 * is written into the scene at once, an estimate is shown for it, and the engine's exact result
 * replaces that. A station the venue's Live Site owns has its controls disabled and wears a lock —
 * the gateway would refuse the change all the same.
 *
 * A station's switch says whether it is in service at the moment the playhead stands at, as the
 * scene's own timeline and the session's edits have it; switching it adds a timed switch at that
 * moment.
 */

import { useState } from "react"
import type { ReactElement } from "react"
import { Button, LabeledField, Panel, SelectBox, StatusTag } from "../../ui/kit"
import { useTerminology } from "../terminology/TerminologyProvider"
import type { RadioInterfaceDocument, WorkbenchDraft } from "./liveEditModel"
import { a3ParamsOf, isLockedNode, obstacleIsEditable, profileOf, stationInService } from "./liveEditModel"
import { NumberField, Slider } from "./fields"
import { LockBadge } from "./LiveSiteGuard"

/** A field of a Radio Interface that a live edit can set. */
export type RadioField = "tx_power_dbm" | "band_center_hz" | "bandwidth_hz" | "pointing_az_deg"

/** A field of a body that an experiment varies. */
export type ObstacleField = "height_m" | "attenuation_db"

/** The Event A3 handover policy's parameters, by the names its schema gives them. */
export type A3Params = {
  readonly hysteresis_db?: number
  readonly time_to_trigger_s?: number
}

export interface StationControlProps {
  readonly draft: WorkbenchDraft
  readonly disabled: boolean
  readonly onSwitch: (nodeId: string, on: boolean) => void
  /** Sets one field of one of a station's Radio Interfaces. */
  readonly onRadio: (nodeId: string, interfaceId: string, field: RadioField, value: number) => void
}

export interface ExperimentParameterProps {
  readonly draft: WorkbenchDraft
  readonly disabled: boolean
  /** The body the two sliders of the place act on; null when the venue has none that may be changed. */
  readonly obstacleId: string | null
  readonly onSelectObstacle: (obstacleId: string) => void
  /** Sets a traffic flow's rate, in packets a second. */
  readonly onFlowRate: (flowId: string, ratePps: number) => void
  /** Sets how high a body stands or what it costs a wave. */
  readonly onObstacle: (obstacleId: string, field: ObstacleField, value: number) => void
  /** Sets the Event A3 handover policy's parameters, binding the policy to the scene when it is not bound. */
  readonly onA3: (params: A3Params) => void
}

/** Whether each Base Station is in service, the way to change it, and the way into its parameters. */
export function StationSwitches({
  draft,
  simTimeS,
  disabled,
  onSwitch,
  onRadio,
}: StationControlProps & { readonly simTimeS: number }): ReactElement {
  const { t } = useTerminology()
  const [openStationId, setOpenStationId] = useState<string | null>(null)
  return (
    <Panel
      label={`${t("Base Station")}开关`}
      description={`改动立即生效：先显示估算，随后由引擎的精确结果替换。${t("Base Station")} 是否在服务按播放头所在的时刻计算。`}
    >
      <ul aria-label="基站开关" className="flex min-w-0 flex-col divide-y divide-border">
        {draft.stationIds.map((nodeId) => {
          const locked = isLockedNode(draft, nodeId)
          const inService = stationInService(draft, nodeId, simTimeS)
          return (
            <li key={nodeId} data-station-id={nodeId} className="flex flex-wrap items-center gap-2 py-2">
              <label className="flex min-w-0 cursor-pointer items-center gap-2 text-sm has-disabled:cursor-not-allowed">
                <input
                  type="checkbox"
                  aria-label={`开关 ${nodeId}`}
                  checked={inService}
                  disabled={disabled || locked}
                  onChange={(event) => onSwitch(nodeId, event.target.checked)}
                />
                <span className="font-mono text-foreground">{nodeId}</span>
              </label>
              <StatusTag tone={inService ? "success" : "neutral"}>{inService ? "在线" : "离线"}</StatusTag>
              {locked && <LockBadge />}
              <Button
                variant="ghost"
                size="sm"
                aria-label={`工参 ${nodeId}`}
                disabled={disabled || locked}
                aria-expanded={openStationId === nodeId}
                onClick={() => setOpenStationId((open) => (open === nodeId ? null : nodeId))}
              >
                工参
              </Button>
            </li>
          )
        })}
      </ul>
      {openStationId !== null && (
        <StationParameters draft={draft} nodeId={openStationId} disabled={disabled} onRadio={onRadio} onClose={() => setOpenStationId(null)} />
      )}
    </Panel>
  )
}

const ANTENNA_WORD: Readonly<Record<string, string>> = {
  "ant.isotropic.v1": "全向天线",
  "ant.directional.v1": "定向天线",
}

/** What a station's Radio Interfaces transmit with, and the way to change it (feature 37). */
function StationParameters({
  draft,
  nodeId,
  disabled,
  onRadio,
  onClose,
}: {
  readonly draft: WorkbenchDraft
  readonly nodeId: string
  readonly disabled: boolean
  readonly onRadio: StationControlProps["onRadio"]
  readonly onClose: () => void
}): ReactElement {
  const { t } = useTerminology()
  const interfaces = profileOf(draft, nodeId)?.interfaces ?? []
  return (
    <div
      role="dialog"
      aria-label={`基站工参 ${nodeId}`}
      className="mt-3 flex min-w-0 flex-col gap-4 rounded-lg border border-border bg-muted/30 p-3"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm font-medium text-foreground">
          {nodeId} 的射频参数（{t("Control Knob")}）
        </p>
        <Button variant="ghost" size="sm" onClick={onClose}>
          收起
        </Button>
      </div>
      {interfaces.map((item) => (
        <RadioInterfaceFields
          key={item.interface_id}
          interface_={item}
          disabled={disabled}
          onCommit={(field, value) => onRadio(nodeId, item.interface_id, field, value)}
        />
      ))}
    </div>
  )
}

/** One Radio Interface: its power, its band, and where its antenna looks. */
function RadioInterfaceFields({
  interface_,
  disabled,
  onCommit,
}: {
  readonly interface_: RadioInterfaceDocument
  readonly disabled: boolean
  readonly onCommit: (field: RadioField, value: number) => void
}): ReactElement {
  const directional = interface_.antenna.type === "ant.directional.v1"
  const pointing = interface_.antenna.params["pointing_az_deg"]
  return (
    <fieldset className="flex min-w-0 flex-col gap-3" disabled={disabled}>
      <legend className="mb-2 text-sm font-medium text-foreground">
        接口 <span className="font-mono">{interface_.interface_id}</span>
        <span className="ml-2 text-xs font-normal text-muted-foreground">{ANTENNA_WORD[interface_.antenna.type] ?? interface_.antenna.type}</span>
      </legend>
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <NumberField label="发射功率 (dBm)" value={interface_.tx_power_dbm} step={0.5} onCommit={(value) => onCommit("tx_power_dbm", value)} />
        <NumberField
          label="中心频率 (GHz)"
          value={Number((interface_.band_center_hz / 1e9).toFixed(6))}
          step={0.001}
          onCommit={(value) => onCommit("band_center_hz", value * 1e9)}
        />
        <NumberField label="带宽 (MHz)" value={interface_.bandwidth_hz / 1e6} step={1} onCommit={(value) => onCommit("bandwidth_hz", value * 1e6)} />
        <Slider
          label="波束指向 (°)"
          value={typeof pointing === "number" ? pointing : 0}
          min={0}
          max={360}
          step={1}
          disabled={disabled || !directional}
          read={(value) => `${value}°`}
          onCommit={(value) => onCommit("pointing_az_deg", value)}
        />
      </div>
      {!directional && <p className="text-xs leading-5 text-muted-foreground">全向天线没有可指向的方向：波束指向只在定向天线上可调。</p>}
    </fieldset>
  )
}

/** The parameters an experiment varies (feature 38): a flow's rate, a body's height and what it costs a wave, and the handover policy's. */
export function ExperimentParameters({
  draft,
  disabled,
  obstacleId,
  onSelectObstacle,
  onFlowRate,
  onObstacle,
  onA3,
}: ExperimentParameterProps): ReactElement {
  const { t } = useTerminology()
  const [flowId, setFlowId] = useState<string | null>(null)
  const flows = Object.values(draft.scenario.traffic_flows)
  const flow = flows.find((item) => item.flow_id === flowId) ?? flows[0]
  const rate = typeof flow?.model.params["rate_pps"] === "number" ? (flow.model.params["rate_pps"] as number) : 0
  const editable = draft.venue.obstacles.filter((obstacle) => obstacleIsEditable(draft, obstacle.obstacle_id))
  const obstacle = editable.find((item) => item.obstacle_id === obstacleId) ?? editable[0] ?? null
  const a3 = a3ParamsOf(draft)
  const hysteresis = typeof a3?.["hysteresis_db"] === "number" ? (a3["hysteresis_db"] as number) : 3
  const trigger = typeof a3?.["time_to_trigger_s"] === "number" ? (a3["time_to_trigger_s"] as number) : 1
  return (
    <Panel label="实验参数" description="拖动滑块即生效：每个滑块停下来后发出一次改动，先按估算显示。">
      <div className="flex min-w-0 flex-col gap-4">
        {flow === undefined ? (
          <p className="text-sm text-muted-foreground">这个场景没有业务流（{t("TrafficFlowSpec")}），没有速率可调。</p>
        ) : (
          <div className="flex min-w-0 flex-col gap-3">
            {flows.length > 1 && (
              <LabeledField label="业务流">
                <SelectBox value={flow.flow_id} disabled={disabled} onChange={(event) => setFlowId(event.target.value)}>
                  {flows.map((item) => (
                    <option key={item.flow_id} value={item.flow_id}>
                      {item.flow_id}
                    </option>
                  ))}
                </SelectBox>
              </LabeledField>
            )}
            <Slider
              label="业务速率 (包/秒)"
              value={rate}
              min={1}
              max={200}
              step={1}
              disabled={disabled}
              read={(value) => `${value} 包/秒`}
              onCommit={(value) => onFlowRate(flow.flow_id, value)}
            />
          </div>
        )}

        {obstacle === null ? (
          <p className="text-sm text-muted-foreground">这个场所没有可以改动的遮挡物（{t("Venue Obstacle")}）。</p>
        ) : (
          <div className="flex min-w-0 flex-col gap-3">
            {editable.length > 1 && (
              <LabeledField label="遮挡物">
                <SelectBox value={obstacle.obstacle_id} disabled={disabled} onChange={(event) => onSelectObstacle(event.target.value)}>
                  {editable.map((item) => (
                    <option key={item.obstacle_id} value={item.obstacle_id}>
                      {item.name === "" ? item.obstacle_id : `${item.name}（${item.obstacle_id}）`}
                    </option>
                  ))}
                </SelectBox>
              </LabeledField>
            )}
            <Slider
              label="楼高 (m)"
              value={obstacle.size_m[2]}
              min={0.5}
              max={30}
              step={0.5}
              disabled={disabled}
              read={(value) => `${value.toFixed(1)} m`}
              onCommit={(value) => onObstacle(obstacle.obstacle_id, "height_m", value)}
            />
            <Slider
              label="遮挡损耗 (dB)"
              value={obstacle.attenuation_db}
              min={0}
              max={40}
              step={1}
              disabled={disabled}
              read={(value) => `${value} dB`}
              onCommit={(value) => onObstacle(obstacle.obstacle_id, "attenuation_db", value)}
            />
          </div>
        )}

        <div className="flex min-w-0 flex-col gap-3">
          {a3 === null ? (
            <div className="flex min-w-0 flex-col gap-2">
              <p className="text-sm text-muted-foreground">
                这个场景没有绑定 Event A3 切换策略（{t("Control Policy Plugin")}）；加入后可以调整它的迟滞与触发时长。
              </p>
              <div>
                <Button variant="outline" size="sm" disabled={disabled} onClick={() => onA3({})}>
                  为场景加入 A3 切换策略
                </Button>
              </div>
            </div>
          ) : (
            <div className="flex min-w-0 flex-col gap-3">
              <Slider
                label="A3 切换迟滞 (dB)"
                value={hysteresis}
                min={0}
                max={15}
                step={0.5}
                disabled={disabled}
                read={(value) => `${value.toFixed(1)} dB`}
                onCommit={(value) => onA3({ hysteresis_db: value })}
              />
              <Slider
                label="A3 触发时长 TTT (s)"
                value={trigger}
                min={0}
                max={5}
                step={0.5}
                disabled={disabled}
                read={(value) => `${value.toFixed(1)} s`}
                onCommit={(value) => onA3({ time_to_trigger_s: value })}
              />
              <p className="text-xs leading-5 text-muted-foreground">策略参数是场景本身的一部分：改动后工作台按新的场景重新开会话并精确计算。</p>
            </div>
          )}
        </div>
      </div>
    </Panel>
  )
}
