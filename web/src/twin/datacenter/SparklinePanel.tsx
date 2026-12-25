/**
 * The readings of a run as small curves (feature 33), from either of two sources: the playback's
 * windows, or the events of a live stream. A card says which of the two it is — the engine's own
 * measure with the run's ConfidenceLevel, or a Live Site's report marked "实测（实时）" — so that a
 * measured reading is never taken for a modelled one, nor the other way round.
 */

import { useEffect, useState } from "react"
import type { ReactElement } from "react"
import { useGatewayClient } from "../../session/SessionContext"
import { ErrorNotice, LoadingNotice } from "../../results/RequestStates"
import { LabeledField, Panel, SelectBox } from "../../ui/kit"
import type { ConfidenceLevel, PlaybackFrameJson } from "../api/types"
import { fetchStreams } from "../realtime/realtimeApi"
import type { RealtimeStreamResponseJson } from "../api/types"
import { LiveSparklineCard } from "../realtime/LiveSparklineCard"
import { readingUnit } from "../realtime/liveBinding"
import { useRealtimeStream } from "../realtime/useRealtimeStream"

/** The measures of the network a playback's windows are read as. */
const PLAYBACK_READINGS: readonly { readonly title: string; readonly unit: string; readonly read: (frame: PlaybackFrameJson) => number | null }[] = [
  { title: "全网平均 SINR", unit: "dB", read: (frame) => frame.network.mean_sinr_db },
  { title: "端到端送达率", unit: "%", read: (frame) => frame.network.e2e_delivery_ratio * 100 },
  { title: "平均端到端时延", unit: "ms", read: (frame) => frame.network.mean_e2e_delay_ms },
]

/** A request the gateway refused, as the typed errors leave it. */
type Failure = unknown

export interface SparklinePanelProps {
  /** The first windows of the run, read for the curves. */
  readonly frames: readonly PlaybackFrameJson[]
  readonly level: ConfidenceLevel
}

/** The readings of a run as small curves, from its playback or from a live stream. */
export function SparklinePanel({ frames, level }: SparklinePanelProps): ReactElement {
  const client = useGatewayClient()
  const [source, setSource] = useState("playback")
  const [streams, setStreams] = useState<readonly RealtimeStreamResponseJson[] | null>(null)
  const [streamsFailure, setStreamsFailure] = useState<Failure>(null)
  const [streamId, setStreamId] = useState("")
  const live = useRealtimeStream(source === "live" && streamId !== "" ? streamId : null)

  // The streams are read only when a person asks for live readings.
  useEffect(() => {
    if (source !== "live" || streams !== null) {
      return
    }
    let current = true
    fetchStreams(client).then(
      (answer) => {
        if (current) {
          setStreams(answer.streams)
          setStreamId(answer.streams[0]?.config.stream_id ?? "")
        }
      },
      (error: unknown) => {
        if (current) {
          setStreamsFailure(error)
        }
      },
    )
    return () => {
      current = false
    }
  }, [client, source, streams])

  return (
    <Panel
      label="实时读数"
      description="把指标画成迷你曲线：可以来自回放的各统计窗口（引擎的测量），也可以来自一条实时数据流的事件（现场的实测上报）。"
      extra={
        <LabeledField label="读数来源" className="w-48">
          <SelectBox value={source} onChange={(event) => setSource(event.target.value)}>
            <option value="playback">回放的窗口</option>
            <option value="live">实时事件</option>
          </SelectBox>
        </LabeledField>
      }
    >
      {source === "playback" &&
        (frames.length === 0 ? (
          <LoadingNotice label="正在读取回放的窗口…" />
        ) : (
          <ul aria-label="回放读数" className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-4">
            {PLAYBACK_READINGS.map((reading) => (
              <LiveSparklineCard
                key={reading.title}
                title={reading.title}
                unit={reading.unit}
                values={frames.flatMap((frame) => {
                  const value = reading.read(frame)
                  return value === null ? [] : [value]
                })}
                source={{ kind: "playback", level }}
              />
            ))}
          </ul>
        ))}
      {source === "live" && (
        <>
          {streamsFailure !== null && <ErrorNotice error={streamsFailure} headline="无法读取数据流：" />}
          {streams !== null && (
            <LabeledField label="实时数据流" className="w-64">
              <SelectBox value={streamId} onChange={(event) => setStreamId(event.target.value)}>
                {streams.length === 0 && <option value="">还没有数据流</option>}
                {streams.map((stream) => (
                  <option key={stream.config.stream_id} value={stream.config.stream_id}>
                    {stream.config.name === "" ? stream.config.stream_id : stream.config.name}
                  </option>
                ))}
              </SelectBox>
            </LabeledField>
          )}
          {streamId !== "" && live.snapshotFailure !== null && <ErrorNotice error={live.snapshotFailure} headline="无法读取数据流的状态：" />}
          {live.readings.length === 0 ? (
            <p className="text-sm leading-6 text-muted-foreground">这条数据流还没有数值读数；事件到达后会显示在这里。</p>
          ) : (
            <ul aria-label="实时读数" className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-4">
              {live.readings.map((measure) => (
                <LiveSparklineCard
                  key={`${measure.nodeId}·${measure.field}`}
                  title={`${measure.nodeId} · ${measure.field}`}
                  values={measure.values}
                  unit={readingUnit(measure.field)}
                  source={{ kind: "live" }}
                />
              ))}
            </ul>
          )}
        </>
      )}
    </Panel>
  )
}
