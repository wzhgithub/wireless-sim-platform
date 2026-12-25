/**
 * The terminals of the scene, the one being watched, and the disturbances let into the scene at
 * the moment the playhead stands at (feature 72).
 *
 * A terminal is chosen from the list or picked on the plan. It can be locked as the target being
 * monitored, so that picking another node does not take the panels away from it. Against it three
 * disturbances can be let in at once, each a change like any other on the workbench — written
 * into the scene, estimated at once, and recomputed exactly:
 *
 * - a burst of traffic: every flow of the terminal carries five times what it did;
 * - an occlusion: a body is set down halfway between the terminal and the station serving it;
 * - a neighbouring jammer: a jammer of the scene is switched on. A scene with no jammer has none
 *   to switch on, and the control says so rather than pretend.
 *
 * A terminal the venue's Live Site owns can be watched but not disturbed: nothing of the site is
 * ever changed.
 */

import type { ReactElement } from "react"
import { Button, CheckField, Panel, StatusTag } from "../../ui/kit"
import type { PlaybackNodeInfoJson, TerminalWindowSampleJson } from "../api/types"
import { useTerminology } from "../terminology/TerminologyProvider"
import { jammerIdsOf, jammerIsEmittingAt, nearestJammerOf, profileOf } from "./liveEditModel"
import type { WorkbenchDraft } from "./liveEditModel"
import { terminalTypeWord } from "../shared/twinScene"
import { LockBadge } from "./LiveSiteGuard"

export interface LiveEventTriggersProps {
  readonly draft: WorkbenchDraft
  readonly disabled: boolean
  /** The node chosen on the plan or in the list; the monitored target unless another is locked. */
  readonly selectedNodeId: string | null
  readonly onSelect: (nodeId: string) => void
  /** The node locked as the monitored target; null when the chosen node is the target. */
  readonly lockedNodeId: string | null
  readonly onLock: (locked: boolean) => void
  readonly cast: readonly PlaybackNodeInfoJson[]
  /** The window the playhead stands in, for what the monitored terminal measured there. */
  readonly sample: TerminalWindowSampleJson | null
  readonly simTimeS: number
  readonly onOccult: () => void
  readonly onBurst: () => void
  readonly onJam: () => void
}

const DASH = "—"

/** The terminals of the scene, the target being monitored, and the disturbances let in against it. */
export function LiveEventTriggers({
  draft,
  disabled,
  selectedNodeId,
  onSelect,
  lockedNodeId,
  onLock,
  cast,
  sample,
  simTimeS,
  onOccult,
  onBurst,
  onJam,
}: LiveEventTriggersProps): ReactElement {
  const { t } = useTerminology()
  const target = lockedNodeId ?? selectedNodeId
  const info = cast.find((node) => node.node_id === target) ?? null
  const lockedSite = target !== null && draft.lockedNodeIds.includes(target)
  const jammers = jammerIdsOf(draft)
  // The jammer a disturbance would switch on: the one nearest to the monitored terminal.
  const nearestJammerId = target === null ? null : nearestJammerOf(draft, sample?.position_m ?? draft.scenario.nodes[target]?.position_m ?? null)
  const nearestJammer = nearestJammerId === null ? undefined : draft.scenario.jammers[nearestJammerId]
  const nearestNode = nearestJammer?.node_id ?? ""
  const jammerWindow =
    nearestJammer === undefined
      ? ""
      : nearestJammer.stop_s === null
        ? `从 ${nearestJammer.start_s} s 起发射`
        : `发射窗口 ${nearestJammer.start_s}–${nearestJammer.stop_s} s`
  const nearestEmitsNow = nearestJammerId !== null && jammerIsEmittingAt(draft, nearestJammerId, simTimeS)
  const noFlows = target === null || !Object.values(draft.scenario.traffic_flows).some((flow) => flow.src_node_id === target || flow.dst_node_id === target)
  const cannot = disabled || target === null || lockedSite

  return (
    <Panel label={t("Terminal Node")} description="选择一个终端查看它的位置与读数；锁定后，监测面板始终跟着它。">
      <div className="flex min-w-0 flex-col gap-3">
        <ul aria-label="终端" className="flex max-h-56 min-w-0 flex-col divide-y divide-border overflow-y-auto">
          {draft.terminalIds.map((nodeId) => (
            <li key={nodeId} data-terminal-id={nodeId} className="flex flex-wrap items-center gap-2 py-1.5 text-sm">
              <Button variant="ghost" size="sm" className="font-mono" aria-label={`选择 ${nodeId}`} onClick={() => onSelect(nodeId)}>
                {nodeId}
              </Button>
              <span className="text-xs text-muted-foreground">{terminalTypeWord(info?.node_id === nodeId ? info.terminal_type : (cast.find((node) => node.node_id === nodeId)?.terminal_type ?? ""))}</span>
              {draft.lockedNodeIds.includes(nodeId) && <LockBadge />}
              {target === nodeId && <StatusTag tone="processing">监测中</StatusTag>}
            </li>
          ))}
        </ul>

        <CheckField
          label="锁定监测对象"
          checked={lockedNodeId !== null}
          disabled={disabled || selectedNodeId === null}
          onChange={onLock}
        />
        {target === null ? (
          <p className="text-sm text-muted-foreground">选择一个终端作为监测对象。</p>
        ) : (
          <dl className="grid grid-cols-[max-content_minmax(0,1fr)] gap-x-4 gap-y-1 text-sm">
            <dt className="text-muted-foreground">监测对象</dt>
            <dd className="font-mono text-foreground">
              {target}
              {lockedNodeId === target && <span className="ml-2 font-sans text-xs text-link">已锁定监测对象</span>}
            </dd>
            <dt className="text-muted-foreground">移动方式</dt>
            <dd className="font-mono text-xs text-foreground">{profileOf(draft, target)?.mobility.type ?? DASH}</dd>
            <dt className="text-muted-foreground">位置 (m)</dt>
            <dd className="font-mono text-foreground">{sample === null ? DASH : sample.position_m.map((value) => value.toFixed(2)).join(", ")}</dd>
            <dt className="text-muted-foreground">服务基站</dt>
            <dd className="font-mono text-foreground">{sample?.serving_node_id ?? info?.serving_node_id ?? DASH}</dd>
            <dt className="text-muted-foreground">RSRP</dt>
            <dd className="font-mono text-foreground">{sample?.rsrp_dbm === null || sample?.rsrp_dbm === undefined ? DASH : `${sample.rsrp_dbm.toFixed(1)} dBm`}</dd>
            <dt className="text-muted-foreground">注入时刻</dt>
            <dd className="font-mono text-foreground">{simTimeS.toFixed(1)} s</dd>
          </dl>
        )}

        <div className="flex min-w-0 flex-col gap-2">
          <p className="text-sm font-medium text-foreground">在当前时刻注入扰动</p>
          <div className="flex flex-wrap items-center gap-2">
            <Button variant="outline" size="sm" disabled={cannot || sample === null || sample.serving_node_id === null} onClick={onOccult}>
              注入遮挡
            </Button>
            <Button variant="outline" size="sm" disabled={cannot || noFlows} onClick={onBurst}>
              突发业务
            </Button>
            <Button variant="outline" size="sm" disabled={cannot || jammers.length === 0} onClick={onJam}>
              邻区干扰
            </Button>
          </div>
          <p className="text-xs leading-5 text-muted-foreground">
            {lockedSite
              ? "这个终端属于现场（Live Site），只被监测，不被扰动。"
              : jammers.length === 0
                ? "这个场景没有干扰机，无法注入邻区干扰。"
                : `邻区干扰会开启离监测对象最近的干扰机 ${nearestJammerId ?? ""}（节点 ${nearestNode}，${jammerWindow}）。${
                    nearestEmitsNow
                      ? "它此刻正在发射：这个动作作为此刻的改动立即生效。"
                      : `播放头在 ${simTimeS.toFixed(1)} s，它此刻不发射：这个动作会写进场景的脚本，并把它的发射窗口挪到这一刻。`
                  }`}
          </p>
        </div>
      </div>
    </Panel>
  )
}
