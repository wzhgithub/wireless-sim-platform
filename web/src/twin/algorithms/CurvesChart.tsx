/**
 * One curve of an algorithm's result as a chart (feature 53), drawn in SVG in the console's own
 * colours, with a second curve of the same measure set over it where there is one to compare.
 *
 * Two measures with two scales are never put on one chart, since that would suggest a relationship
 * that is not in the numbers: a page gives this chart the lines of one measure only. Every value
 * the chart draws is in a table beside it, as every chart of the console's is.
 */

import type { ReactElement } from "react"
import { useChartTheme } from "../../ui/chartTheme"
import { DataTable } from "../../ui/kit"
import type { DataTableColumnLike } from "../../ui/kit"
import { cn } from "../../lib/utils"
import type { AlgorithmValueOrigin } from "../api/types"
import { formatMeasure } from "../datacenter/format"
import { placeBetween } from "../datacenter/scale"
import { originLabel } from "./provenance"

/** One line of the chart, and the word it is known by. */
export interface CurveLine {
  /** The word the legend and the table's column name the line by. */
  readonly label: string
  readonly values: readonly number[]
  /** Where the line's values come from; the legend says so beside its name. */
  readonly origin: AlgorithmValueOrigin
  /** The line of a second result set set over the first: drawn dashed. */
  readonly overlay?: boolean
}

export interface CurveChartProps {
  /** The measure's name, as the algorithm gives it: the chart's name and its table's. */
  readonly name: string
  readonly unit: string
  readonly lines: readonly CurveLine[]
  readonly className?: string
}

/** How the chart is laid out, in its own units. */
const WIDTH = 560
const HEIGHT = 150
const LEFT = 44
const RIGHT = 12
const TOP = 12
const BOTTOM = 22

/** The most rows a chart's table has: a longer curve is read every so many points, and the table says how many. */
const MOST_TABLE_ROWS = 24

/** A scale that covers the readings with a little room above and below them. */
function scaleOf(readings: readonly number[]): readonly [number, number] {
  if (readings.length === 0) {
    return [0, 1]
  }
  const low = Math.min(...readings)
  const high = Math.max(...readings)
  const span = high - low
  // Readings as far apart as numbers can be leave no room between the ends of the scale to spare.
  const room = Number.isFinite(span) ? (span || Math.abs(high) || 1) * 0.08 : 0
  const lowest = low - room
  const highest = high + room
  return Number.isFinite(lowest) && Number.isFinite(highest) ? [lowest, highest] : [low, high]
}

const finiteOf = (values: readonly number[]): number[] => values.filter((value) => Number.isFinite(value))

/** The height on the plot at which a reading is drawn: the top of it for the greatest reading, the bottom for the least. */
function heightOf(value: number, low: number, high: number, plotHeight: number): number {
  return TOP + plotHeight - (placeBetween(value, low, high) ?? 0.5) * plotHeight
}

/** The points of one line, as the chart's own coordinates. */
function pointsOf(values: readonly number[], low: number, high: number, plotWidth: number, plotHeight: number): string {
  const count = values.length
  return finiteOf(values)
    .map((value, index) => {
      const x = LEFT + (count <= 1 ? plotWidth / 2 : (index / (count - 1)) * plotWidth)
      return `${x.toFixed(2)},${heightOf(value, low, high, plotHeight).toFixed(2)}`
    })
    .join(" ")
}

/** The table's stride: every so many points, so that the table stays short and says how it was read. */
export function tableStride(length: number): number {
  return Math.max(1, Math.ceil(length / MOST_TABLE_ROWS))
}

/** One measure of an algorithm's result, as a chart with its values in a table. */
export function CurveChart({ name, unit, lines, className }: CurveChartProps): ReactElement {
  const theme = useChartTheme()
  const plotWidth = WIDTH - LEFT - RIGHT
  const plotHeight = HEIGHT - TOP - BOTTOM
  const drawn = lines.filter((line) => line.values.length > 0)
  const [low, high] = scaleOf(drawn.flatMap((line) => finiteOf(line.values)))
  const length = Math.max(0, ...lines.map((line) => line.values.length))
  const stride = tableStride(length)
  const first = drawn[0]
  const description =
    first === undefined
      ? "这条曲线没有数据点"
      : `${name}：${first.values.length} 个数据点，${formatMeasure(Math.min(...finiteOf(first.values)))} 到 ${formatMeasure(Math.max(...finiteOf(first.values)))} ${unit}`.trim()

  return (
    <figure className={cn("flex min-w-0 flex-col gap-3", className)}>
      <div className="flex min-w-0 flex-col gap-1.5">
        <figcaption className="flex flex-wrap items-center gap-x-4 gap-y-1 text-sm leading-5 text-foreground">
          <span className="font-medium">{name}</span>
          {unit !== "" && <span className="text-muted-foreground">{unit}</span>}
          {lines.map((line) => (
            <span key={line.label} className="inline-flex items-center gap-1.5 text-xs text-muted-foreground">
              <span
                aria-hidden="true"
                className={cn("inline-block w-5 border-t-2", line.overlay === true ? "border-dashed" : "border-solid")}
                style={{ borderColor: line.overlay === true ? theme.palette[1] : theme.palette[0] }}
              />
              {line.label}
              <span className="sr-only">，</span>
              <span className="text-muted-foreground/80">· {originLabel(line.origin)}</span>
            </span>
          ))}
        </figcaption>
      </div>
      {drawn.length === 0 ? (
        <p className="text-sm leading-6 text-muted-foreground">{description}</p>
      ) : (
        <div className="grid min-w-0 gap-4 lg:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]">
          <svg
            role="img"
            aria-label={name}
            aria-description={description}
            viewBox={`0 0 ${WIDTH} ${HEIGHT}`}
            className="block h-auto w-full min-w-0"
            preserveAspectRatio="xMidYMid meet"
          >
            {/* The scale of the measure, written at the top and the bottom of the plot. */}
            <g stroke={theme.grid} strokeWidth={1}>
              <line x1={LEFT} x2={WIDTH - RIGHT} y1={TOP} y2={TOP} />
              <line x1={LEFT} x2={WIDTH - RIGHT} y1={HEIGHT - BOTTOM} y2={HEIGHT - BOTTOM} />
            </g>
            <g fill={theme.mutedText} fontSize={11} fontFamily="var(--font-sans)">
              <text x={LEFT - 8} y={TOP + 4} textAnchor="end">
                {formatMeasure(high)}
              </text>
              <text x={LEFT - 8} y={HEIGHT - BOTTOM + 4} textAnchor="end">
                {formatMeasure(low)}
              </text>
              <text x={LEFT} y={HEIGHT - 6}>
                0
              </text>
              <text x={WIDTH - RIGHT} y={HEIGHT - 6} textAnchor="end">
                {length > 0 ? String(length - 1) : "0"}
              </text>
            </g>
            {drawn.map((line) =>
              line.values.length === 1 ? (
                <circle
                  key={line.label}
                  cx={LEFT + plotWidth / 2}
                  cy={heightOf(finiteOf(line.values)[0] ?? low, low, high, plotHeight)}
                  r={3}
                  fill={line.overlay === true ? theme.palette[1] : theme.palette[0]}
                />
              ) : (
                <polyline
                  key={line.label}
                  points={pointsOf(line.values, low, high, plotWidth, plotHeight)}
                  fill="none"
                  stroke={line.overlay === true ? theme.palette[1] : theme.palette[0]}
                  strokeWidth={2}
                  strokeDasharray={line.overlay === true ? "6 4" : undefined}
                  strokeLinejoin="round"
                  strokeLinecap="round"
                />
              ),
            )}
          </svg>
          <div className="min-w-0">
            <DataTable
              caption={name}
              bare
              className="max-h-56 overflow-y-auto"
              tableClassName="text-xs"
              columns={["点", ...lines.map((line) => line.label)] satisfies readonly DataTableColumnLike[]}
            >
              {Array.from({ length: Math.ceil(length / stride) }, (_row, row) => {
                const index = row * stride
                return (
                  <tr key={index}>
                    <td className="cell-number">{index}</td>
                    {lines.map((line) => {
                      const value = line.values[index]
                      return (
                        <td key={line.label} className="cell-number">
                          {value === undefined ? "—" : formatMeasure(value)}
                        </td>
                      )
                    })}
                  </tr>
                )
              })}
            </DataTable>
            {stride > 1 && (
              <p className="mt-1 text-xs leading-5 text-muted-foreground">表里每 {stride} 个点读出一个；图上画出全部 {length} 个。</p>
            )}
          </div>
        </div>
      )}
    </figure>
  )
}
