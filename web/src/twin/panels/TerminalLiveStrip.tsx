/**
 * The strip under the scene of the Twin Workspace that reads the terminal on screen — the one a
 * person chose, or the one the view follows — as the reference page 课题四 reads the terminal it
 * follows at the foot of its scene: who the terminal is and how it stands, and what it measured in
 * the window on screen.
 *
 * Every number is the engine's, read from the window of the run at the playhead. While no run is on
 * screen the strip reads a dash for each measure and says that the scene is the preview of its
 * script, in the words every preview is shown under (`SCRIPT_PREVIEW_LABEL`): nothing of the radio
 * is made up for a terminal that was not computed.
 */

import { ChevronRight } from "lucide-react"
import type { ReactElement } from "react"
import type { PlaybackNodeInfoJson, TerminalWindowSampleJson } from "../api/types"
import { SCRIPT_PREVIEW_LABEL } from "../shared/scriptPreviewMotion"
import { terminalTypeWord } from "../shared/twinScene"
import { formatMbps, formatMs, formatPower } from "./formatters"

export interface TerminalLiveStripProps {
  /** The terminal on screen: the one chosen, or the one followed; null where there is none. */
  readonly node: PlaybackNodeInfoJson | null
  /** What the terminal measured in the window on screen; null while no run is on screen. */
  readonly sample: TerminalWindowSampleJson | null
  /** Opens the detail of the terminal's traffic, where the page has one to open. */
  readonly onDrillDown?: () => void
  readonly className?: string
}

/** The mark that stands for a terminal in the strip: the first character of how its type is named. */
function markOf(node: PlaybackNodeInfoJson): string {
  return terminalTypeWord(node.terminal_type).charAt(0).toUpperCase()
}

/** One measure of the strip: its name, and what it reads — a number with its unit, or a dash. */
function Measure({ name, reading, unit }: { readonly name: string; readonly reading: string | null; readonly unit: string }): ReactElement {
  return (
    <div className="twin-live-measure" data-measure={name}>
      <dt>{name}</dt>
      <dd>
        {reading === null ? (
          "—"
        ) : (
          <>
            <strong>{reading}</strong> <em>{unit}</em>
          </>
        )}
      </dd>
    </div>
  )
}

/** The strip under the scene that reads the terminal on screen. */
export function TerminalLiveStrip({ node, sample, onDrillDown, className }: TerminalLiveStripProps): ReactElement {
  if (node === null) {
    return (
      <section aria-label="终端实时读数" className={className}>
        <div className="twin-live-strip twin-live-strip-empty">点击场景中的一个终端，这里读出它在当前窗口的实时读数。</div>
      </section>
    )
  }
  // How the terminal stands: the station serving it, and whether a building stands between them.
  const serving = sample?.serving_node_id ?? node.serving_node_id
  const occluded = sample?.occluded === true
  // What the window says of the link: whether a building stands between the terminal and its station.
  const condition = sample === null ? SCRIPT_PREVIEW_LABEL : occluded ? "被建筑遮挡" : "直视链路"
  return (
    <section aria-label="终端实时读数" className={className}>
      <div className="twin-live-strip">
        <div className="twin-live-who">
          <span aria-hidden="true" className="twin-live-mark" data-occluded={occluded || undefined}>
            {markOf(node)}
          </span>
          <div className="twin-live-identity">
            <b className="twin-live-name">{node.node_id}</b>
            <div className="twin-live-condition" data-occluded={occluded || undefined}>
              {terminalTypeWord(node.terminal_type)}
              <span className="twin-live-sep">·</span>
              {condition}
              <span className="twin-live-sep">·</span>
              {serving === null ? "无服务基站" : <span>服务基站 {serving}</span>}
            </div>
          </div>
        </div>
        <dl className="twin-live-measures">
          <Measure name="RSRP" reading={sample === null || sample.rsrp_dbm === null ? null : formatPower(sample.rsrp_dbm)} unit="dBm" />
          <Measure name="SINR" reading={sample === null || sample.sinr_db === null ? null : formatPower(sample.sinr_db)} unit="dB" />
          <Measure name="有效吞吐" reading={sample === null ? null : formatMbps(sample.effective_throughput_mbps).replace(" Mbit/s", "")} unit="Mbit/s" />
          <Measure name="排队" reading={sample === null ? null : String(sample.queue_depth)} unit="包" />
          <Measure name="重传" reading={sample === null ? null : String(sample.retransmissions)} unit="次" />
          <Measure name="平均时延" reading={sample === null || sample.mean_latency_ms === null ? null : formatMs(sample.mean_latency_ms).replace(" ms", "")} unit="ms" />
        </dl>
        {sample === null ? (
          // No run of the scene is on screen: the strip says so, in the words every preview is shown under.
          <p className="twin-live-preview" data-preview>
            {SCRIPT_PREVIEW_LABEL}
          </p>
        ) : onDrillDown !== undefined ? (
          <button type="button" className="twin-live-link" onClick={onDrillDown}>
            业务明细
            <ChevronRight aria-hidden="true" />
          </button>
        ) : null}
      </div>
    </section>
  )
}
