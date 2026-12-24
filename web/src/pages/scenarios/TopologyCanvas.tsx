/**
 * The topology canvas: React Flow drawn over the editor's model.
 *
 * The canvas is the scenario's top view — a node's place on it is the node's
 * horizontal position in the document, and its height is a field in the side
 * panel. This component holds no document state of its own: it maps
 * `documentToCanvas`'s output onto React Flow nodes and edges (the link's
 * label is the distance between its ends), lets the nodes be dragged (the
 * document is told only when a drag stops), and reports clicks and
 * connections back through its props. Everything the canvas shows is decided
 * by `model.ts`, which the tests drive without this library.
 */

import {
  Background,
  BackgroundVariant,
  BaseEdge,
  EdgeLabelRenderer,
  getBezierPath,
  Handle,
  Position,
  ReactFlow,
  useViewport,
} from "@xyflow/react"
import type {
  Edge,
  EdgeProps,
  FitViewOptions,
  Node,
  NodeChangeset,
  NodeProps,
} from "@xyflow/react"
import "@xyflow/react/dist/style.css"
import { useState } from "react"
import type { CSSProperties, ReactElement } from "react"
import { useColorScheme } from "../../ui/theme"
import { ROLE_LABELS } from "./model"
import type { CanvasEdge, CanvasNode } from "./model"

type ScenarioNodeData = Record<string, unknown> & { label: string; role: string; profileId: string }

/**
 * The zoom from which the canvas draws the names of the nodes.
 *
 * A node's name is 60 units wide on the canvas whatever the zoom, while the distance between
 * two nodes is their distance in the scenario times the zoom. At the network's own scale the
 * names of a generated network lie on top of one another — fifty pairs of them in a network of
 * thirty-seven nodes — so the canvas draws the marks alone there. At a zoom of four, five pairs
 * still overlap; at eight, two; at fifteen, none. Eight is where the names are drawn: nearly
 * every name is clear there, and the user can enlarge further to separate the rest.
 */
export const NAME_ZOOM_THRESHOLD = 8

/** The least the canvas shrinks the network: enough to see one spread over kilometres whole. */
export const CANVAS_MIN_ZOOM = 0.05

/**
 * The most the user may enlarge the canvas: far enough past the zoom from which the names are
 * drawn that the closest nodes of a dense network — three metres apart — have room for their
 * names too, and some room further.
 */
export const CANVAS_MAX_ZOOM = NAME_ZOOM_THRESHOLD * 2.5

/**
 * The most the canvas enlarges the network when it fits the view to it: not at all.
 *
 * Fitting the view is what the canvas does on its own, and it must not turn a dense network
 * into a block of overlapping names. Enlarging is the user's own act, done to read one part of
 * the network, and the names follow it.
 */
export const FIT_MAX_ZOOM = 1

/** Whether the canvas draws the names of the nodes at a zoom. */
export function showsNodeNames(zoom: number): boolean {
  return zoom >= NAME_ZOOM_THRESHOLD
}

/** Whether the canvas draws one node's name: every name at a zoom that has room for them, and
 * always the name of the node the user selected, which is the one they are working on. */
export function showsNodeName(zoom: number, selected: boolean): boolean {
  return selected || showsNodeNames(zoom)
}

/**
 * The scale that keeps text the size of text on the canvas, whatever the zoom: the canvas
 * enlarges everything drawn on it, so a node's name is drawn at the scale that undoes that.
 * Without it a name would be thirty times too wide at a zoom of thirty.
 */
export function textSizeScale(zoom: number): number {
  return zoom > 0 ? 1 / zoom : 1
}

function ScenarioNodeView({ data, selected }: NodeProps<Node<ScenarioNodeData>>): ReactElement {
  // Each node reads the canvas's zoom itself: that is how the canvas library tells a node.
  const { zoom } = useViewport()
  return (
    <div
      className={selected ? "scenario-node is-selected" : "scenario-node"}
      style={{ "--canvas-text-scale": textSizeScale(zoom) } as CSSProperties}
    >
      {showsNodeName(zoom, selected) && (
        <>
          <span className="scenario-node-name">{data.label}</span>
          <span className="scenario-node-role">{data.role}</span>
        </>
      )}
      <Handle type="target" position={Position.Top} />
      <Handle type="source" position={Position.Bottom} />
    </div>
  )
}

/**
 * The zoom from which the canvas writes each link's length on it.
 *
 * A dense network has more links than nodes, and every link carries its length, so the lengths
 * are left out until the canvas is enlarged enough to give them room: no later than the names,
 * since a link is longer than the space its two names need.
 */
export const LINK_ZOOM_THRESHOLD = NAME_ZOOM_THRESHOLD

/** Whether the canvas writes the length of a link on it at a zoom. */
export function showsLinkLength(zoom: number): boolean {
  return zoom >= LINK_ZOOM_THRESHOLD
}

/** The scale of a link's line on the canvas: one pixel wide, whatever the zoom. */
export function linkScale(zoom: number): number {
  return textSizeScale(zoom)
}

/** The scale of a link's length on the canvas: the size of text, whatever the zoom. */
export function linkLengthScale(zoom: number): number {
  return textSizeScale(zoom)
}

type ScenarioEdgeData = Record<string, unknown> & { length: string }

/** A link of the scenario: the line between two nodes, and its length as text on it. */
function ScenarioEdgeView({ id, sourceX, sourceY, targetX, targetY, data, selected }: EdgeProps<Edge<ScenarioEdgeData>>): ReactElement {
  const { zoom } = useViewport()
  const [path, labelX, labelY] = getBezierPath({ sourceX, sourceY, targetX, targetY })
  return (
    <>
      <BaseEdge
        id={id}
        path={path}
        className={selected ? "scenario-link is-selected" : "scenario-link"}
        // The link is drawn on the canvas, outside any node, so it carries the scale itself.
        style={{ "--canvas-text-scale": linkScale(zoom) } as CSSProperties}
      />
      {showsLinkLength(zoom) && data !== undefined && data.length !== undefined && (
        <EdgeLabelRenderer>
          <span
            className="scenario-link-length"
            style={{
              transform: `translate(-50%, -50%) translate(${labelX}px, ${labelY}px) scale(${linkLengthScale(zoom)})`,
            }}
          >
            {data.length}
          </span>
        </EdgeLabelRenderer>
      )}
    </>
  )
}

const NODE_TYPES = { scenario: ScenarioNodeView }
const EDGE_TYPES = { scenario: ScenarioEdgeView }

/** How the canvas fits the view to the network when it mounts: the whole network, with a margin
 * so that a node at its edge is not cut by the canvas's border, never enlarged. */
export function canvasFitViewOptions(): FitViewOptions {
  return { padding: 0.15, minZoom: CANVAS_MIN_ZOOM, maxZoom: FIT_MAX_ZOOM }
}

export interface TopologyCanvasProps {
  readonly nodes: readonly CanvasNode[]
  readonly edges: readonly CanvasEdge[]
  readonly selectedNodeId: string | null
  readonly selectedLinkId: string | null
  /** A drag ended: the node's horizontal position changed on the canvas. */
  onMoveNode(nodeId: string, x: number, y: number): void
  /** The user drew a connection between two nodes on the canvas. */
  onConnectNodes(srcNodeId: string, dstNodeId: string): void
  onSelectNode(nodeId: string | null): void
  onSelectLink(linkId: string | null): void
}

export function TopologyCanvas(props: TopologyCanvasProps): ReactElement {
  const [dragging, setDragging] = useState<Record<string, { x: number; y: number }>>({})
  // The canvas is drawn in the console's scheme: without it the library's own
  // colours follow the system's preference (`light-dark()`), so a reader whose
  // system is dark saw a near-black slab inside the light 画布 card. The
  // library's prop is `forceColorMode` in this version, and takes the same two
  // answers the console's scheme takes.
  const scheme = useColorScheme()
  const rfNodes: Node<ScenarioNodeData>[] = props.nodes.map((node) => ({
    id: node.nodeId,
    type: "scenario",
    position: { x: dragging[node.nodeId]?.x ?? node.x, y: dragging[node.nodeId]?.y ?? node.y },
    selected: node.nodeId === props.selectedNodeId,
    data: { label: node.label, role: ROLE_LABELS[node.role] ?? node.role, profileId: node.profileId },
  }))
  const rfEdges: Edge[] = props.edges.map((edge) => ({
    id: edge.id,
    source: edge.source,
    target: edge.target,
    type: "scenario",
    data: { length: edge.label },
    selected: edge.id === props.selectedLinkId,
  }))
  return (
    <div className="scenario-canvas">
      <ReactFlow
        nodes={rfNodes}
        edges={rfEdges}
        nodeTypes={NODE_TYPES}
        edgeTypes={EDGE_TYPES}
        forceColorMode={scheme}
        // The canvas library's own mark in the corner of the canvas: the console is not a demo.
        proOptions={{ hideAttribution: true }}
        fitView
        fitViewOptions={canvasFitViewOptions()}
        minZoom={CANVAS_MIN_ZOOM}
        maxZoom={CANVAS_MAX_ZOOM}
        onNodesChange={(changeset: NodeChangeset<Node<ScenarioNodeData>>) => {
          for (const change of changeset.getByType("position")) {
            if (change.position !== undefined) {
              const position = change.position
              setDragging((previous) => ({ ...previous, [change.id]: position }))
            }
          }
        }}
        onNodeDragStop={(_, node) => {
          props.onMoveNode(node.id, node.position.x, node.position.y)
          setDragging((previous) => {
            const next = { ...previous }
            delete next[node.id]
            return next
          })
        }}
        onNodeClick={(_, node) => props.onSelectNode(node.id)}
        onEdgeClick={(_, edge) => props.onSelectLink(edge.id)}
        onPaneClick={() => {
          props.onSelectNode(null)
          props.onSelectLink(null)
        }}
        onConnect={(connection) => {
          if (connection.source !== undefined && connection.target !== undefined && connection.source !== connection.target) {
            props.onConnectNodes(connection.source, connection.target)
          }
        }}
      >
        <Background variant={BackgroundVariant.Dots} />
      </ReactFlow>
    </div>
  )
}
