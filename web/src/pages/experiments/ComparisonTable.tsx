/**
 * The table a comparison is read from: the kit's DataTable in shape, but without a card of its
 * own — a comparison's table sits inside a named panel or a chart's figure, and a surface inside
 * a surface would draw one hairline too many — and taking the kit's column shape, so a column of
 * figures can name its header with the classes its cells carry: a right-aligned header over the
 * right-aligned numbers under it, and no header sitting oddly left of its column of values.
 *
 * The console's chart figure carries its own companion table (`ChartTable`, beside
 * `EChartFigure`), which takes the columns' names only; this part is what that one should grow
 * into, and it lives beside the pages that need it until it does.
 */

import type { ReactElement, ReactNode } from "react"
import { cn } from "../../lib/utils"
import type { DataTableColumnLike } from "../../ui/kit"

export interface ComparisonTableProps {
  /** The table's name: read in place of a caption. */
  readonly caption: string
  /** The columns, in order: each a name alone, or a name with the classes its header carries. */
  readonly columns: readonly DataTableColumnLike[]
  readonly className?: string
  /** The rows, each a `tr` of as many cells as there are columns. */
  readonly children: ReactNode
}

/** The borderless table of values a comparison — and a chart — is read from. */
export function ComparisonTable({ caption, columns, className, children }: ComparisonTableProps): ReactElement {
  return (
    <div className={cn("chart-table min-w-0 overflow-x-auto", className)}>
      <table className="console-table w-full border-collapse text-left">
        <caption className="visually-hidden">{caption}</caption>
        <thead>
          <tr>
            {columns.map((column, index) => {
              const label = typeof column === "string" ? column : column.label
              const classes = typeof column === "string" ? undefined : column.className
              return (
                // The column's place goes into the key: a table may name two columns alike, and
                // React keeps duplicates apart by the key alone.
                <th key={`${index}-${label}`} scope="col" className={classes}>
                  {label}
                </th>
              )
            })}
          </tr>
        </thead>
        <tbody className="divide-y divide-border">{children}</tbody>
      </table>
    </div>
  )
}
