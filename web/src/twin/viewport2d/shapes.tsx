/**
 * How one thing of the scene is drawn on the plan: a body, something a radio wave ignores, a
 * node, the line to the station serving it, a ray through what blocks it, and the ring of a
 * handover. Each is drawn in the venue's own metres, inside the group that carries the view of
 * the place — so a body's size is its size in metres, and a page of a later slice can draw
 * beside them in the same metres.
 *
 * What a thing is drawn as says what it is, and never by colour alone: a station is a mast, a
 * terminal is a mark by its type, a station that is off is hollow, a selected node wears a ring,
 * a node behind a building a dashed one, and what belongs to a Live Site sits in a cage.
 */

import type { ReactElement } from "react"
import { useChartTheme } from "../../ui/chartTheme"
import type { ChartTheme } from "../../ui/chartTheme"
import type { AccessLine, HandoverPulse, PropagationRay, SceneNode, SceneObstacle, SceneScenery } from "../shared/twinScene"
import { glyphOf, nodeColour, nodeRadiusMetres, stationColourAt, trafficDotCount } from "../shared/nodeGlyphs"
import { TRAFFIC_DOT_SECONDS } from "../shared/nodeGlyphs"

/** The stations of the scene in the order their colours are given out; passed to each shape that needs a station's colour. */
export type StationOrder = readonly string[]

/** The colour of the station an id names, by its place among the stations; null where it is not among them. */
function colourOfStation(stationId: string, order: StationOrder, theme: ChartTheme): string | null {
  const index = order.indexOf(stationId)
  return index < 0 ? null : stationColourAt(index, theme)
}

/** The outline of a jammer's mark: a burst of eight spikes round a centre. */
function burstPath(x: number, y: number, radius: number): string {
  const points = Array.from({ length: 16 }, (_, index) => {
    const reach = index % 2 === 0 ? radius * 1.3 : radius * 0.6
    const angle = (index / 16) * Math.PI * 2
    const command = index === 0 ? "M" : "L"
    return [command, x + reach * Math.cos(angle), y + reach * Math.sin(angle)].join(" ")
  })
  return `${points.join(" ")} Z`
}

/** The turn of a body on the plan, as the plan draws it (its y axis is turned up, so a turn is mirrored). */
const turnOf = (obstacle: SceneObstacle): string => `rotate(${-obstacle.yawDeg} ${obstacle.position[0]} ${obstacle.position[1]})`

const outline = { vectorEffect: "non-scaling-stroke" } as const

/** A body a radio wave may have to pass through. */
export function ObstacleShape({ obstacle, highlighted }: { readonly obstacle: SceneObstacle; readonly highlighted: boolean }): ReactElement {
  const theme = useChartTheme()
  const [x, y] = obstacle.position
  const [width, depth, height] = obstacle.size
  const common = {
    "data-obstacle-id": obstacle.id,
    "data-site-locked": obstacle.siteLocked ? "true" : undefined,
    "data-highlighted": highlighted ? "true" : undefined,
    fill: highlighted ? theme.error : theme.text,
    fillOpacity: obstacle.siteLocked ? 0.1 : highlighted ? 0.22 : 0.08,
    stroke: obstacle.siteLocked ? theme.mutedText : highlighted ? theme.error : theme.mutedText,
    strokeDasharray: obstacle.siteLocked ? "6 4" : undefined,
    strokeWidth: highlighted ? 2 : 1,
    ...outline,
  }
  if (obstacle.shape === "polygon") {
    return (
      <polygon
        {...common}
        points={(obstacle.footprint ?? []).map(([px, py]) => `${px},${py}`).join(" ")}
        data-height-m={height}
      />
    )
  }
  if (obstacle.shape === "cylinder") {
    return <ellipse {...common} cx={x} cy={y} rx={width / 2} ry={depth / 2} data-height-m={height} />
  }
  return (
    <rect
      {...common}
      x={x - width / 2}
      y={y - depth / 2}
      width={width}
      height={depth}
      transform={obstacle.yawDeg === 0 ? undefined : turnOf(obstacle)}
      data-height-m={height}
    />
  )
}

/** Something drawn in a venue that a radio wave ignores. */
export function SceneryShape({ item }: { readonly item: SceneScenery }): ReactElement {
  const theme = useChartTheme()
  const common = { "data-scenery-id": item.id, "data-kind": item.kind, ...outline }
  if (item.kind === "label") {
    // The caption is written where the viewports write their own text, not in the turned group.
    return <circle {...common} cx={item.position[0]} cy={item.position[1]} r={0.3} fill={theme.mutedText} />
  }
  if (item.kind === "tree") {
    return <circle {...common} cx={item.position[0]} cy={item.position[1]} r={Math.max(item.size[0] / 2, 0.5)} fill={theme.success} fillOpacity={0.45} />
  }
  if (item.kind === "green") {
    return (
      <ellipse
        {...common}
        cx={item.position[0]}
        cy={item.position[1]}
        rx={item.size[0] / 2}
        ry={item.size[1] / 2}
        fill={theme.success}
        fillOpacity={0.16}
      />
    )
  }
  if (item.points.length >= 2) {
    return (
      <polyline
        {...common}
        points={item.points.map(([px, py]) => `${px},${py}`).join(" ")}
        fill="none"
        stroke={item.kind === "river" ? theme.palette[1] : theme.mutedText}
        strokeOpacity={0.55}
        strokeWidth={item.kind === "river" ? 3 : 2}
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    )
  }
  return (
    <rect
      {...common}
      x={item.position[0] - item.size[0] / 2}
      y={item.position[1] - item.size[1] / 2}
      width={item.size[0]}
      height={item.size[1]}
      fill={item.kind === "river" ? theme.palette[1] : theme.mutedText}
      fillOpacity={0.3}
    />
  )
}

/**
 * The line from a terminal to the station serving it, in the station's colour, with dots
 * running along it where traffic flows: towards the station for uplink, away from it for
 * downlink, and as many of them as the traffic's rate. The dots are an illustration of the
 * traffic, not a count of its packets. Where the traffic is stilled no dot is drawn, as the
 * three-dimensional scene draws none.
 */
export function AccessLineMark({
  line,
  from,
  to,
  stationOrder = [],
  trafficFlowing = true,
}: {
  readonly line: AccessLine
  readonly from: SceneNode
  readonly to: SceneNode
  readonly stationOrder?: StationOrder
  /** Whether the dots of traffic run along the line. */
  readonly trafficFlowing?: boolean
}): ReactElement {
  const theme = useChartTheme()
  const colour = colourOfStation(line.stationId, stationOrder, theme) ?? theme.primary
  // Traffic runs from the sender to the receiver.
  const [start, end] = line.direction === "uplink" ? [from, to] : [to, from]
  const path = `M ${start.position[0]} ${start.position[1]} L ${end.position[0]} ${end.position[1]}`
  const dots = trafficFlowing ? trafficDotCount(line) : 0
  // The line and its dots stand under one group, the dots in a group of their own: an SVG line
  // is no container, and a browser paints nothing that is put inside it.
  return (
    <g>
      <line
        data-access-line={`${line.terminalId}>${line.stationId}`}
        data-direction={line.direction}
        x1={from.position[0]}
        y1={from.position[1]}
        x2={to.position[0]}
        y2={to.position[1]}
        stroke={colour}
        strokeOpacity={line.active ? 0.55 : 0.18}
        strokeWidth={line.active ? 1.5 : 1}
        {...outline}
      />
      {dots > 0 && (
        <g>
          {Array.from({ length: dots }, (_, index) => (
            <circle key={index} data-traffic-dot={`${line.terminalId}>${line.stationId}`} r={2.5} fill={colour}>
              <animateMotion
                dur={`${TRAFFIC_DOT_SECONDS}s`}
                begin={`${-(index / dots) * TRAFFIC_DOT_SECONDS}s`}
                repeatCount="indefinite"
                path={path}
              />
              <animate attributeName="r" values="0;2.5;0" dur={`${TRAFFIC_DOT_SECONDS}s`} begin={`${-(index / dots) * TRAFFIC_DOT_SECONDS}s`} repeatCount="indefinite" />
            </circle>
          ))}
        </g>
      )}
    </g>
  )
}

/** The way a radio wave takes from a node to the station serving it, through what stands on it. */
export function PropagationRayMark({ ray, from, to }: { readonly ray: PropagationRay; readonly from: SceneNode; readonly to: SceneNode }): ReactElement {
  const theme = useChartTheme()
  return (
    <line
      data-ray={`${ray.fromId}>${ray.toId}`}
      x1={from.position[0]}
      y1={from.position[1]}
      x2={to.position[0]}
      y2={to.position[1]}
      stroke={theme.error}
      strokeWidth={2}
      strokeDasharray="8 5"
      {...outline}
    />
  )
}

/** A Cell Handover: a ring that spreads from the terminal that handed over, in the colour of the station it came to. */
export function HandoverRing({
  pulse,
  at,
  scale,
  stationOrder = [],
}: {
  readonly pulse: HandoverPulse
  readonly at: SceneNode
  readonly scale: number
  readonly stationOrder?: StationOrder
}): ReactElement {
  const theme = useChartTheme()
  const radius = nodeRadiusMetres(at, scale)
  const [x, y] = at.position
  return (
    <circle
      data-handover-of={pulse.nodeId}
      data-handover-to={pulse.toId}
      cx={x}
      cy={y}
      fill="none"
      stroke={colourOfStation(pulse.toId, stationOrder, theme) ?? theme.palette[3]}
      strokeWidth={2}
      {...outline}
    >
      <animate attributeName="r" values={`${radius};${radius * 5}`} dur="1.4s" repeatCount="indefinite" />
      <animate attributeName="stroke-opacity" values="0.9;0" dur="1.4s" repeatCount="indefinite" />
    </circle>
  )
}

/** A node's mark. */
export function NodeGlyph({
  node,
  selected,
  scale,
  stationOrder = [],
}: {
  readonly node: SceneNode
  readonly selected: boolean
  readonly scale: number
  readonly stationOrder?: StationOrder
}): ReactElement {
  const theme = useChartTheme()
  const colour = nodeColour(node, theme, stationOrder)
  const [x, y] = node.position
  const r = nodeRadiusMetres(node, scale)
  const common = {
    "data-node-id": node.id,
    "data-kind": node.kind,
    "data-terminal-type": node.terminalType || undefined,
    "data-online": node.online ? "true" : "false",
    "data-selected": selected ? "true" : undefined,
    "data-site-locked": node.siteLocked ? "true" : undefined,
    "data-occluded": node.occluded ? "true" : undefined,
  }
  // A station that is off is hollow: what it is is still readable, and that it is off is too.
  const fill = node.online ? colour : "none"
  const stroke = node.online ? "none" : colour
  const glyph: ReactElement = (() => {
    switch (glyphOf(node)) {
      case "mast":
        return (
          <>
            <path d={`M ${x} ${y + r} L ${x - r * 0.85} ${y - r * 0.7} L ${x + r * 0.85} ${y - r * 0.7} Z`} fill={fill} stroke={stroke} strokeWidth={1} {...outline} />
            <circle cx={x} cy={y - r * 0.7} r={r * 0.22} fill={colour} />
          </>
        )
      case "cabinet":
        // A core gateway: a cabinet wider than it is deep, with a door, and no mast.
        return (
          <>
            <rect x={x - r} y={y - r * 0.75} width={r * 2} height={r * 1.5} rx={r * 0.2} fill={fill} stroke={stroke} strokeWidth={1} {...outline} />
            <rect x={x - r * 0.35} y={y - r * 0.45} width={r * 0.7} height={r * 0.9} fill={node.online ? theme.surface : "none"} {...outline} />
          </>
        )
      case "square":
        return <rect x={x - r} y={y - r} width={r * 2} height={r * 2} rx={r * 0.25} fill={fill} stroke={stroke} strokeWidth={1} {...outline} />
      case "diamond":
        return <rect x={x - r} y={y - r} width={r * 2} height={r * 2} fill={fill} stroke={stroke} strokeWidth={1} transform={`rotate(45 ${x} ${y})`} {...outline} />
      case "lens":
        return (
          <>
            <rect x={x - r} y={y - r} width={r * 2} height={r * 2} fill={fill} stroke={stroke} strokeWidth={1} {...outline} />
            <circle cx={x} cy={y} r={r * 0.4} fill={node.online ? theme.surface : colour} />
          </>
        )
      case "ring":
        return <circle cx={x} cy={y} r={r * 0.7} fill="none" stroke={colour} strokeWidth={r * 0.45} {...outline} />
      case "burst":
        return (
          <path
            d={burstPath(x, y, r)}
            fill={fill}
            stroke={stroke}
            strokeWidth={1}
            {...outline}
          />
        )
      default:
        return <circle cx={x} cy={y} r={r} fill={fill} stroke={stroke} strokeWidth={1} {...outline} />
    }
  })()
  return (
    <g {...common}>
      {glyph}
      {selected && <circle cx={x} cy={y} r={r * 1.7} fill="none" stroke={theme.text} strokeWidth={1.5} {...outline} />}
      {node.occluded && <circle cx={x} cy={y} r={r * 2.4} fill="none" stroke={theme.error} strokeWidth={1.5} strokeDasharray="3 3" {...outline} />}
      {node.siteLocked && <rect x={x - r * 2.6} y={y - r * 2.6} width={r * 5.2} height={r * 5.2} fill="none" stroke={theme.text} strokeWidth={1} {...outline} />}
    </g>
  )
}
