/**
 * What a run measured over its time, as curves that move with the playhead (features 63 and 64):
 * the network's mean SINR, and — for the node a person chose — each of its measures beside it.
 *
 * Every measure has a chart of its own, on its own scale, all sharing one time axis and one
 * playhead: two measures are never put on one chart, since two scales on one chart suggest a
 * relationship that is not in the numbers. Each chart is drawn in SVG rather than by a chart
 * library, so that it follows the playhead without being made again for every window, and is
 * drawn the same where nothing is put on screen.
 *
 * On each chart, the windows in which the chosen terminal was behind a building are shaded, and
 * every event of the run's timeline that falls in the charts' time is marked. Each chart has a
 * table of its values beside it, and the pointer reads out every measure at one moment at once.
 *
 * Drawn compact, for a dock that has room for one column, the curves stand one to a line and the
 * tables are left out: the readout under the curves still gives each measure at any moment.
 */

import { useState } from "react"
import type { KeyboardEvent, PointerEvent, ReactElement } from "react"
import { useChartTheme } from "../../ui/chartTheme"
import { cn } from "../../lib/utils"
import type { PlaybackEventMarkerJson, PlaybackMetaJson } from "../api/types"
import { eventKindSlot, eventKindWord } from "../playback/eventKinds"
import type { WindowPoint } from "../playback/frameStore"
import { formatSimClock } from "../playback/SimClock"
import { formatMbps } from "./formatters"

export interface TimeSeriesChartsProps {
  /** The windows of the run that have been read, in order. */
  readonly points: readonly WindowPoint[]
  readonly meta: PlaybackMetaJson | null
  readonly simTimeS: number
  /** The node whose measures are plotted beside the network's; null for the network's alone. */
  readonly nodeId: string | null
  /** Takes the playhead to a moment, when the mark of an event is chosen. */
  readonly onSeek: (timeS: number) => void
  /** Drawn for a dock: the curves one to a line, without their tables of values. */
  readonly compact?: boolean
  readonly className?: string
}

/** How a chart is laid out, in its own units: a plot with room about it for what is written. */
const WIDTH = 600
const HEIGHT = 132
const LEFT = 44
const RIGHT = 12
const TOP = 12
const BOTTOM = 20
const PLOT_WIDTH = WIDTH - LEFT - RIGHT
const PLOT_HEIGHT = HEIGHT - TOP - BOTTOM

/** The least a chart's table has between two of its rows: one window in so many, that the table stays short. */
const TABLE_STRIDE = 10

/** One measure of the run over its windows. */
interface Measure {
  readonly title: string
  /** The measure's reading in one window, or null where it was not measured. */
  readonly read: (point: WindowPoint) => number | null
  readonly format: (value: number) => string
}

const carriesTraffic = (role: string): boolean => role === "gateway" || role === "relay"

/**
 * Where a node stands among the stations, or among the terminals, of a run's cast: the order
 * each window's line keeps its readings in. Neither is found: -1.
 */
function placeInCast(meta: PlaybackMetaJson, nodeId: string): { readonly station: number; readonly terminal: number } {
  return {
    station: meta.nodes.filter((node) => carriesTraffic(node.role)).findIndex((node) => node.node_id === nodeId),
    terminal: meta.nodes.filter((node) => !carriesTraffic(node.role)).findIndex((node) => node.node_id === nodeId),
  }
}

/** A reading out of a window's line, or null where it was not measured. */
function readingOf(readings: ArrayLike<number>, index: number): number | null {
  const reading = index < 0 ? undefined : readings[index]
  return reading === undefined || Number.isNaN(reading) ? null : reading
}

/** The measures plotted: the network's, and then those of the chosen node, a station's or a terminal's. */
export function measuresOf(meta: PlaybackMetaJson | null, nodeId: string | null): readonly Measure[] {
  const network: Measure = { title: "全网平均 SINR", read: (point) => point.meanSinrDb, format: (value) => value.toFixed(1) }
  if (meta === null || nodeId === null) {
    return [network]
  }
  const stationIndex = placeInCast(meta, nodeId).station
  if (stationIndex >= 0) {
    return [
      network,
      { title: "下行吞吐", read: (point) => readingOf(point.stationDownlink, stationIndex), format: formatMbps },
      { title: "上行吞吐", read: (point) => readingOf(point.stationUplink, stationIndex), format: formatMbps },
      { title: "PRB 利用率", read: (point) => readingOf(point.stationPrb, stationIndex), format: (value) => `${Math.round(value * 100)}%` },
    ]
  }
  const terminalIndex = placeInCast(meta, nodeId).terminal
  if (terminalIndex < 0) {
    return [network]
  }
  return [
    network,
    { title: "RSRP", read: (point) => readingOf(point.terminalRsrp, terminalIndex), format: (value) => `${value.toFixed(1)} dBm` },
    { title: "SINR", read: (point) => readingOf(point.terminalSinr, terminalIndex), format: (value) => `${value.toFixed(1)} dB` },
    { title: "有效吞吐", read: (point) => readingOf(point.terminalThroughput, terminalIndex), format: formatMbps },
    { title: "队列深度", read: (point) => readingOf(point.terminalQueue, terminalIndex), format: (value) => `${value} 个` },
  ]
}

/** How long one window is, read from the first two windows of the run. */
function windowLengthOf(points: readonly WindowPoint[]): number {
  return points.length >= 2 ? (points[1]?.startS ?? 0) - (points[0]?.startS ?? 0) : 0.1
}

/** A scale that covers the readings with a little room above and below them. */
function scaleOf(readings: readonly number[]): readonly [number, number] {
  if (readings.length === 0) {
    return [0, 1]
  }
  const low = Math.min(...readings)
  const high = Math.max(...readings)
  const room = (high - low || Math.abs(high) || 1) * 0.08
  return [low - room, high + room]
}

/** The runs of windows over which something held, as the times they run from and to. */
export function bandsOf(
  points: readonly WindowPoint[],
  holds: (point: WindowPoint) => boolean,
  windowS: number,
): { fromS: number; toS: number }[] {
  const bands: { fromS: number; toS: number }[] = []
  for (const point of points) {
    if (!holds(point)) {
      continue
    }
    const open = bands.at(-1)
    if (open !== undefined && Math.abs(open.toS - point.startS) < 1e-9) {
      open.toS = point.startS + windowS
    } else {
      bands.push({ fromS: point.startS, toS: point.startS + windowS })
    }
  }
  return bands
}

/** The moments a chart's table reads the chart at: every so many windows, at each event, and at the playhead. */
export function tableTimes(
  points: readonly WindowPoint[],
  events: readonly PlaybackEventMarkerJson[],
  simTimeS: number,
  windowS: number,
): readonly number[] {
  const first = points[0]?.startS
  const last = points.at(-1)?.startS
  if (first === undefined || last === undefined) {
    return []
  }
  const within = (time: number): boolean => time >= first - 1e-9 && time <= last + windowS + 1e-9
  const atPlayhead = Math.min(last, Math.max(first, Math.floor(simTimeS / windowS + 1e-9) * windowS))
  const times = [
    ...points.filter((_point, index) => index % TABLE_STRIDE === 0).map((point) => point.startS),
    ...events.map((event) => event.sim_time_s).filter(within),
    atPlayhead,
  ]
  return [...new Set(times)].sort((earlier, later) => earlier - later)
}

interface ChartProps {
  readonly measure: Measure
  readonly points: readonly WindowPoint[]
  readonly windowS: number
  readonly simTimeS: number
  readonly events: readonly PlaybackEventMarkerJson[]
  readonly bands: readonly { readonly fromS: number; readonly toS: number }[]
  readonly hoveredS: number | null
  readonly onHover: (timeS: number | null) => void
  readonly onSeek: (timeS: number) => void
  readonly compact: boolean
}

/** One measure over the run's time, in SVG, with a table of its values unless drawn compact. */
function LineChart({ measure, points, windowS, simTimeS, events, bands, hoveredS, onHover, onSeek, compact }: ChartProps): ReactElement {
  const theme = useChartTheme()
  const first = points[0]
  if (first === undefined) {
    return <></>
  }
  const fromS = first.startS
  const toS = (points.at(-1)?.startS ?? fromS) + windowS
  const xOf = (time: number): number => LEFT + ((time - fromS) / (toS - fromS || 1)) * PLOT_WIDTH
  const readings = points.map((point) => measure.read(point))
  const [low, high] = scaleOf(readings.filter((reading): reading is number => reading !== null))
  const yOf = (value: number): number => TOP + (1 - (value - low) / (high - low || 1)) * PLOT_HEIGHT

  // Nothing measured leaves a gap in the line, not a point at zero.
  let line = ""
  readings.forEach((reading, index) => {
    if (reading === null) {
      return
    }
    const joins = readings[index - 1] !== null && readings[index - 1] !== undefined
    line += `${joins ? "L" : "M"} ${xOf(points[index]?.startS ?? fromS).toFixed(2)} ${yOf(reading).toFixed(2)} `
  })

  const hovered = hoveredS === null ? undefined : nearestPoint(points, hoveredS)
  const hoveredReading = hovered === undefined ? null : measure.read(hovered)

  return (
    <figure className="flex min-w-0 flex-col gap-2">
      <h3 className="text-sm leading-5 font-medium text-foreground">{measure.title}</h3>
      <svg
        role="img"
        aria-label={measure.title}
        viewBox={`0 0 ${WIDTH} ${HEIGHT}`}
        className="block h-auto w-full"
        onPointerMove={(event: PointerEvent<SVGSVGElement>) => {
          // The chart is drawn to the width of its panel: the pointer's place is taken as a share of it.
          const box = event.currentTarget.getBoundingClientRect()
          const across = box.width > 0 ? ((event.clientX - box.left) / box.width) * WIDTH : event.clientX
          const share = Math.min(1, Math.max(0, (across - LEFT) / PLOT_WIDTH))
          onHover(fromS + share * (toS - fromS))
        }}
        onPointerLeave={() => onHover(null)}
      >
        {bands.map((band, index) => (
          <rect
            key={index}
            data-band="occlusion"
            x={xOf(band.fromS)}
            y={TOP}
            width={Math.max(0, xOf(band.toS) - xOf(band.fromS))}
            height={PLOT_HEIGHT}
            fill={theme.palette[eventKindSlot("occlusion")] ?? theme.primary}
            fillOpacity={0.14}
          />
        ))}
        {[low, (low + high) / 2, high].map((tick) => (
          <g key={tick}>
            <line x1={LEFT} x2={WIDTH - RIGHT} y1={yOf(tick)} y2={yOf(tick)} stroke={theme.grid} strokeWidth={1} />
            <text x={LEFT - 6} y={yOf(tick) + 4} textAnchor="end" fontSize={11} fill={theme.mutedText}>
              {measure.format(tick)}
            </text>
          </g>
        ))}
        <text x={LEFT} y={HEIGHT - 5} fontSize={11} fill={theme.mutedText}>
          {formatSimClock(fromS)}
        </text>
        <text x={WIDTH - RIGHT} y={HEIGHT - 5} textAnchor="end" fontSize={11} fill={theme.mutedText}>
          {formatSimClock(toS)}
        </text>
        <path
          data-series={measure.title}
          d={line}
          fill="none"
          stroke={theme.palette[0] ?? theme.primary}
          strokeWidth={2}
          strokeLinejoin="round"
          strokeLinecap="round"
        />
        {events
          .filter((event) => event.sim_time_s >= fromS && event.sim_time_s <= toS)
          .map((event, index) => {
            const at = xOf(event.sim_time_s)
            const colour = theme.palette[eventKindSlot(event.kind)] ?? theme.primary
            const name = `跳到 ${eventKindWord(event.kind)} ${formatSimClock(event.sim_time_s)}`
            return (
              <g
                key={`${event.kind}-${index}`}
                role="button"
                tabIndex={0}
                data-event-kind={event.kind}
                aria-label={name}
                className="cursor-pointer"
                onClick={() => onSeek(event.sim_time_s)}
                onKeyDown={(pressed: KeyboardEvent<SVGGElement>) => {
                  if (pressed.key === "Enter" || pressed.key === " ") {
                    pressed.preventDefault()
                    onSeek(event.sim_time_s)
                  }
                }}
              >
                <title>{name}</title>
                <line x1={at} x2={at} y1={TOP} y2={TOP + PLOT_HEIGHT} stroke={colour} strokeWidth={1} />
                <path d={`M ${at - 4} ${TOP - 8} L ${at + 4} ${TOP - 8} L ${at} ${TOP - 1} Z`} fill={colour} />
              </g>
            )
          })}
        {simTimeS >= fromS && simTimeS <= toS && (
          <line
            data-playhead
            x1={xOf(simTimeS)}
            x2={xOf(simTimeS)}
            y1={TOP}
            y2={TOP + PLOT_HEIGHT}
            stroke={theme.text}
            strokeWidth={1.5}
            strokeDasharray="6 4"
          />
        )}
        {hovered !== undefined && (
          <>
            <line x1={xOf(hovered.startS)} x2={xOf(hovered.startS)} y1={TOP} y2={TOP + PLOT_HEIGHT} stroke={theme.mutedText} strokeWidth={1} />
            {hoveredReading !== null && (
              <circle
                cx={xOf(hovered.startS)}
                cy={yOf(hoveredReading)}
                r={4}
                fill={theme.palette[0] ?? theme.primary}
                stroke={theme.surface}
                strokeWidth={2}
              />
            )}
          </>
        )}
      </svg>
      {compact ? null : (
      <div className="max-h-64 overflow-auto rounded-lg border border-border">
        <table className="console-table w-full border-collapse text-left">
          <caption className="visually-hidden">{measure.title} 的数值</caption>
          <thead>
            <tr>
              <th scope="col">时间</th>
              <th scope="col" className="text-right">
                {measure.title}
              </th>
            </tr>
          </thead>
          <tbody className="divide-y divide-border">
            {tableTimes(points, events, simTimeS, windowS).map((time) => {
              const point = nearestPoint(points, time)
              const reading = point === undefined ? null : measure.read(point)
              return (
                <tr key={time}>
                  <td className="cell-number">{formatSimClock(time)}</td>
                  <td className="cell-number">{reading === null ? "—" : measure.format(reading)}</td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
      )}
    </figure>
  )
}

/** The window whose start is nearest to a moment; undefined when there is no window. */
function nearestPoint(points: readonly WindowPoint[], timeS: number): WindowPoint | undefined {
  let nearest = points[0]
  for (const point of points) {
    if (nearest === undefined || Math.abs(point.startS - timeS) < Math.abs(nearest.startS - timeS)) {
      nearest = point
    }
  }
  return nearest
}

/** The curves of a run over its time, with one playhead through them all. */
export function TimeSeriesCharts({ points, meta, simTimeS, nodeId, onSeek, compact = false, className }: TimeSeriesChartsProps): ReactElement {
  const [hoveredS, setHoveredS] = useState<number | null>(null)
  if (points.length === 0) {
    return <p className={cn("text-sm leading-6 text-muted-foreground", className)}>还没有可绘制的窗口。</p>
  }
  const windowS = windowLengthOf(points)
  const measures = measuresOf(meta, nodeId)
  const terminalIndex = meta === null || nodeId === null ? -1 : placeInCast(meta, nodeId).terminal
  const bands = terminalIndex < 0 ? [] : bandsOf(points, (point) => point.terminalOccluded[terminalIndex] === 1, windowS)
  const hovered = hoveredS === null ? undefined : nearestPoint(points, hoveredS)

  return (
    <div className={cn("flex min-w-0 flex-col gap-4", className)}>
      <div className={compact ? "flex min-w-0 flex-col gap-3" : "grid gap-4 lg:grid-cols-2"}>
        {measures.map((measure) => (
          <LineChart
            key={measure.title}
            measure={measure}
            points={points}
            windowS={windowS}
            simTimeS={simTimeS}
            events={meta?.events ?? []}
            bands={bands}
            hoveredS={hoveredS}
            onHover={setHoveredS}
            onSeek={onSeek}
            compact={compact}
          />
        ))}
      </div>
      <output
        role="status"
        aria-label="图表读数"
        className="rounded-lg border border-border bg-card px-3 py-2 text-xs leading-5 text-muted-foreground"
      >
        {hovered === undefined || hoveredS === null
          ? "把指针移到任一条曲线上，读出各条曲线在同一时刻的值。"
          : [
              `t ${hoveredS.toFixed(2)} s`,
              ...measures.map((measure) => {
                const reading = measure.read(hovered)
                return `${measure.title} ${reading === null ? "—" : measure.format(reading)}`
              }),
            ].join(" · ")}
      </output>
    </div>
  )
}
