/**
 * Every terminal of a run as a list a person can search (feature 34): by id, by type or by the
 * station serving it; kept to those that handed over, or to those behind a building, when asked.
 *
 * A run may hold more than a thousand terminals. The list draws only the rows its viewport
 * shows (`./useVirtualRows`), leaving room for the rest, so that the page holds a window of
 * rows however long the run's cast is — and a search still finds any terminal, because it is
 * made over the whole cast before a row is drawn.
 *
 * Each row is the way to choose a terminal — by a press anywhere on the row — and to find it in the
 * view; where a page offers it, the way to take the view along after a terminal that moves. What a
 * row reads of a terminal is the page's to say: the power it received, as the pages of a run read
 * it, or the rate it carried and the blocks it was given, as the monitor of the workspace reads
 * them. A terminal a person chose is never called a user: it is a terminal, whatever vocabulary is
 * in use.
 */

import { CheckField, Input, SelectBox, LabeledField } from "../../ui/kit"
import { LocateFixed, Search } from "lucide-react"
import { useRef, useState } from "react"
import type { ReactElement } from "react"
import type { PlaybackNodeInfoJson, TerminalWindowSampleJson } from "../api/types"
import { MOBILE_TERMINAL_TYPES } from "../shared/scriptPreviewMotion"
import { terminalTypeWord } from "../shared/twinScene"
import { formatMbps, formatPower } from "./formatters"
import { useVirtualRows } from "./useVirtualRows"

export interface TerminalListProps {
  /** The run's terminals, as its cast lists them. */
  readonly nodes: readonly PlaybackNodeInfoJson[]
  /** What each terminal measured in the window being shown, by id. */
  readonly samples: ReadonlyMap<string, TerminalWindowSampleJson>
  readonly selectedNodeId: string | null
  readonly onSelect: (nodeId: string) => void
  /** Takes the view close to the terminal. */
  readonly onLocate: (nodeId: string) => void
  /** What a row reads of a terminal: the power it received, or the rate it carried and the blocks it was given. */
  readonly measure?: "power" | "rate"
  /** Takes the view along after a terminal that moves; offered for each terminal that does. */
  readonly onFollow?: (nodeId: string) => void
  /** The list's name, as a reader hears it; the page's own name for its terminals where none is given. */
  readonly label?: string
  /** Whether the line under the filters says how many terminals the list holds; a page that counts them beside the list leaves it out. */
  readonly summary?: boolean
  readonly className?: string
}

/** Whether a terminal moves by itself, so that a view can follow it. */
const movesOnItsOwn = (node: PlaybackNodeInfoJson): boolean => node.terminal_type === "pedestrian" || MOBILE_TERMINAL_TYPES.includes(node.terminal_type)

/** How tall one row is, in pixels. */
const ROW_HEIGHT_PX = 36

/** What keeps a terminal in the list. */
export interface TerminalFilter {
  /** Matched against the id, the type and the station serving it, in any letter case. */
  readonly query: string
  readonly type: string
  readonly handoverOnly: boolean
  readonly occludedOnly: boolean
}

export const NO_TERMINAL_FILTER: TerminalFilter = { query: "", type: "", handoverOnly: false, occludedOnly: false }

/** The terminals that pass a filter, in the order the cast lists them. */
export function filterTerminals(
  nodes: readonly PlaybackNodeInfoJson[],
  samples: ReadonlyMap<string, TerminalWindowSampleJson>,
  filter: TerminalFilter,
): readonly PlaybackNodeInfoJson[] {
  const query = filter.query.trim().toLowerCase()
  return nodes.filter((node) => {
    const sample = samples.get(node.node_id)
    if (filter.handoverOnly && (sample?.handover_count ?? 0) === 0) {
      return false
    }
    if (filter.occludedOnly && sample?.occluded !== true) {
      return false
    }
    if (filter.type !== "" && node.terminal_type !== filter.type) {
      return false
    }
    if (query === "") {
      return true
    }
    return [node.node_id, terminalTypeWord(node.terminal_type), sample?.serving_node_id ?? ""].some((word) =>
      word.toLowerCase().includes(query),
    )
  })
}

/** The types of terminal in the run's cast, in the order they first appear. */
function typesOf(nodes: readonly PlaybackNodeInfoJson[]): readonly string[] {
  return [...new Set(nodes.map((node) => node.terminal_type).filter((type) => type !== ""))]
}

/** The run's terminals: searchable, filterable and drawn a window at a time. */
export function TerminalList({ nodes, samples, selectedNodeId, onSelect, onLocate, measure = "power", onFollow, label = "终端", summary = true, className }: TerminalListProps): ReactElement {
  const [filter, setFilter] = useState<TerminalFilter>(NO_TERMINAL_FILTER)
  const shown = filterTerminals(nodes, samples, filter)
  const viewport = useRef<HTMLDivElement | null>(null)
  const list = useVirtualRows(shown.length, ROW_HEIGHT_PX, viewport)
  const { first, end, roomAbove, roomBelow } = list.rows

  return (
    <div className={className}>
      <div className="flex flex-wrap items-start gap-3">
        <LabeledField label="搜索终端" className="min-w-48 flex-1">
          <Input
            type="search"
            prefix={<Search />}
            placeholder="编号、类型或服务基站"
            value={filter.query}
            onChange={(event) => setFilter((current) => ({ ...current, query: event.target.value }))}
          />
        </LabeledField>
        <LabeledField label="终端类型" className="w-36">
          <SelectBox value={filter.type} onChange={(event) => setFilter((current) => ({ ...current, type: event.target.value }))}>
            <option value="">全部类型</option>
            {typesOf(nodes).map((type) => (
              <option key={type} value={type}>
                {terminalTypeWord(type)}
              </option>
            ))}
          </SelectBox>
        </LabeledField>
        <div className="flex h-24 flex-col justify-end gap-1.5 pt-5">
          <CheckField
            label="仅看发生切换的"
            checked={filter.handoverOnly}
            onChange={(handoverOnly) => setFilter((current) => ({ ...current, handoverOnly }))}
          />
          <CheckField
            label="仅看被遮挡的"
            checked={filter.occludedOnly}
            onChange={(occludedOnly) => setFilter((current) => ({ ...current, occludedOnly }))}
          />
        </div>
      </div>
      {summary && (
        <p role="status" className="mt-3 text-xs leading-5 text-muted-foreground">
          共 {nodes.length.toLocaleString("en-US")} 个终端
          {shown.length === nodes.length ? "" : `，符合 ${shown.length.toLocaleString("en-US")} 个`}
        </p>
      )}
      {shown.length === 0 ? (
        <p className="mt-3 text-sm leading-6 text-muted-foreground">没有符合这些条件的终端。</p>
      ) : (
        <div
          ref={viewport}
          role="list"
          aria-label={label}
          className="mt-2 h-90 overflow-y-auto rounded-lg border border-border"
          onScroll={list.onScroll}
        >
          {roomAbove > 0 && <div aria-hidden="true" style={{ height: roomAbove }} />}
          {shown.slice(first, end).map((node) => {
            const sample = samples.get(node.node_id)
            const chosen = node.node_id === selectedNodeId
            return (
              <div
                key={node.node_id}
                role="listitem"
                aria-current={chosen ? "true" : undefined}
                className={`flex cursor-pointer items-center gap-2 border-b border-border px-3 last:border-b-0 ${
                  chosen ? "bg-link-soft" : "hover:bg-muted/50"
                }`}
                style={{ height: ROW_HEIGHT_PX }}
                // A press anywhere on the row chooses its terminal; a press on one of its buttons is that button's own.
                onClick={(event) => {
                  if ((event.target as HTMLElement).closest("button") === null) {
                    onSelect(node.node_id)
                  }
                }}
              >
                <span aria-hidden="true" className="size-2 shrink-0 rounded-full bg-control" data-terminal-type={node.terminal_type} />
                {measure === "rate" ? (
                  // For a dock with one narrow column: which terminal, and the rate it carried and the blocks it was
                  // given in the window, as the engine measured them. Its type and its station are read in the row's tip.
                  <>
                    <span className="min-w-0 flex-1 truncate font-mono text-xs leading-5 text-foreground" title={`${terminalTypeWord(node.terminal_type)} · ${sample?.serving_node_id ?? "无服务基站"}`}>
                      {node.node_id}
                    </span>
                    <span data-measure="rate" className="w-20 shrink-0 text-right text-xs leading-5 tabular-nums text-foreground">
                      {sample === undefined ? "—" : formatMbps(sample.effective_throughput_mbps)}
                    </span>
                    <span data-measure="blocks" className="w-11 shrink-0 text-right text-xs leading-5 tabular-nums text-muted-foreground">
                      {sample === undefined ? "—" : `${String(sample.prb_used)} 块`}
                    </span>
                  </>
                ) : (
                  // The power the terminal received, with its type and the station serving it.
                  <>
                    <span className="w-24 shrink-0 font-mono text-xs leading-5 text-foreground">{node.node_id}</span>
                    <span className="w-24 shrink-0 text-sm leading-5 text-muted-foreground">{terminalTypeWord(node.terminal_type)}</span>
                    <span className="min-w-0 flex-1 truncate font-mono text-xs leading-5 text-muted-foreground">
                      {sample?.serving_node_id ?? "无服务基站"}
                    </span>
                    <span className="w-24 shrink-0 text-right text-sm leading-5 tabular-nums text-foreground">
                      {sample === undefined ? "—" : `${formatPower(sample.rsrp_dbm)} dBm`}
                    </span>
                  </>
                )}
                <span className="flex shrink-0 gap-1">
                  {measure === "power" && <span className="text-xs leading-5 text-muted-foreground">{sample?.occluded ? "遮挡" : ""}</span>}
                  {onFollow !== undefined && movesOnItsOwn(node) && (
                    <button
                      type="button"
                      aria-label={`跟随 ${node.node_id}`}
                      title="让视角跟随这个终端"
                      className="cursor-pointer rounded-md px-2 py-1 text-xs leading-5 text-link hover:bg-card"
                      onClick={() => onFollow(node.node_id)}
                    >
                      跟随
                    </button>
                  )}
                  {measure === "power" && (
                    <button
                      type="button"
                      aria-label={`选择 ${node.node_id}`}
                      className="cursor-pointer rounded-md px-2 py-1 text-xs leading-5 text-link hover:bg-card"
                      onClick={() => onSelect(node.node_id)}
                    >
                      选择
                    </button>
                  )}
                  <button
                    type="button"
                    aria-label={`定位 ${node.node_id}`}
                    title="在视图中定位"
                    className="cursor-pointer rounded-md p-1 text-muted-foreground hover:bg-card hover:text-foreground"
                    onClick={() => onLocate(node.node_id)}
                  >
                    <LocateFixed className="size-3.5" />
                  </button>
                </span>
              </div>
            )
          })}
          {roomBelow > 0 && <div aria-hidden="true" style={{ height: roomBelow }} />}
        </div>
      )}
    </div>
  )
}
