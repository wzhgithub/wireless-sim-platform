/**
 * What a page is laid out with, as a dashboard in the manner of shadcn/ui: a page's heading, a
 * card and a card with its name, the numbers a page leads with, a table of records, the fields of
 * one record, a line between two things, and the state of a thing in a word.
 *
 * Each keeps the names and roles the tests address: a card with its name is a region of that name
 * with a heading, a table is a table with its column headers, and a state is its word in a tag.
 */

import type { HTMLAttributes, ReactElement, ReactNode } from "react"
import { Fragment } from "react"
import { cn } from "../lib/utils"
import type { Tone } from "./status"

/** A card: a surface set off from the page by a hairline and the faintest of shadows. */
export function Card({
  className,
  ...props
}: {
  readonly className?: string
  readonly children?: ReactNode
} & Omit<HTMLAttributes<HTMLDivElement>, "className">): ReactElement {
  return <div className={cn("rounded-xl border border-border bg-card text-card-foreground shadow-card", className)} {...props} />
}

export interface PanelProps {
  /** The panel's name: its heading, and the name of the region it is. */
  readonly label: string
  /** The level of its heading: the second inside a page, the third inside another panel. */
  readonly level?: 2 | 3
  /** What the panel offers to do, set at the end of its heading's line. */
  readonly extra?: ReactNode
  /** A sentence under the name, on what the panel holds. */
  readonly description?: string
  /** An icon that stands for what the panel holds, on a tinted tile before its name. */
  readonly icon?: ReactNode
  readonly className?: string
  /** A panel whose content goes to its edge (a table) keeps no space around it. */
  readonly flush?: boolean
  readonly children: ReactNode
}

/** A named panel of a page: a card with its name on a line of its own. A third-level
 * panel inside another one stays quiet — a heading and its content, no card of its own —
 * so that a page never draws a card inside a card inside a card. */
export function Panel({
  label,
  level = 2,
  extra,
  description,
  icon,
  className,
  flush = false,
  children,
}: PanelProps): ReactElement {
  const Heading = level === 3 ? "h3" : "h2"
  const quiet = level === 3
  return (
    <section
      aria-label={label}
      className={cn(
        "flex min-w-0 flex-col overflow-hidden",
        quiet ? "gap-3" : "rounded-xl border border-border bg-card shadow-card",
        className,
      )}
    >
      <div
        className={cn(
          "flex min-h-12 flex-wrap items-center justify-between gap-x-4 gap-y-2",
          quiet ? "pr-1" : "border-b border-border px-5 py-3",
        )}
      >
        <div className="flex min-w-0 items-center gap-3">
          {icon !== undefined && (
            <span
              aria-hidden="true"
              className="flex size-9 shrink-0 items-center justify-center rounded-md bg-link-soft text-link [&_svg]:size-[18px]"
            >
              {icon}
            </span>
          )}
          <div className="flex min-w-0 flex-col gap-0.5">
            <Heading className={cn("text-sm leading-5 font-semibold text-foreground", quiet && "pt-1")}>
              {label}
            </Heading>
            {description !== undefined && (
              <p className="text-xs leading-5 text-muted-foreground">{description}</p>
            )}
          </div>
        </div>
        {extra !== undefined && <div className="flex flex-wrap items-center gap-2">{extra}</div>}
      </div>
      <div className={cn("flex min-w-0 flex-1 flex-col gap-4", !flush && !quiet && "p-5")}>{children}</div>
    </section>
  )
}

/** A line between two things. */
export function Separator({ className }: { readonly className?: string }): ReactElement {
  return (
    <div
      role="none"
      className={cn("h-px w-full shrink-0 bg-border", className)}
    />
  )
}

export interface PageHeaderProps {
  /** The page's name, as its one heading of the first level. */
  readonly title: string
  /** One sentence on what the page is for. */
  readonly description?: string
  /** What the page offers to do, set at the end of the heading's line. */
  readonly extra?: ReactNode
}

/** A page's heading: its name, what it is for, and what it offers to do. */
export function PageHeader({ title, description, extra }: PageHeaderProps): ReactElement {
  return (
    <header className="flex flex-wrap items-end justify-between gap-x-6 gap-y-3">
      <div className="flex min-w-0 flex-col gap-1">
        <h1 className="text-2xl leading-8 font-semibold tracking-tight text-foreground">{title}</h1>
        {description !== undefined && (
          <p className="max-w-3xl text-sm leading-6 text-muted-foreground">{description}</p>
        )}
      </div>
      {extra !== undefined && <div className="flex flex-wrap items-center gap-2">{extra}</div>}
    </header>
  )
}

/** The numbers a page leads with, side by side; they share a row as the window allows. */
export function StatGrid({
  children,
  className,
  note,
}: {
  readonly children: ReactNode
  readonly className?: string
  /** One sentence on what the numbers count, where that is not the whole of a thing. */
  readonly note?: string
}): ReactElement {
  const grid = (
    <div className={cn("grid grid-cols-2 gap-3 md:grid-cols-4", className)}>{children}</div>
  )
  if (note === undefined) {
    return grid
  }
  return (
    <div className="flex flex-col gap-2">
      {grid}
      <p className="text-xs leading-5 text-muted-foreground">{note}</p>
    </div>
  )
}

export interface StatCardProps {
  readonly label: string
  /** The number as the page writes it for reading: "97.3%", "12.35 dB", "1,000". */
  readonly value: string
  /** An icon that stands for the number, on a ground of its tone. */
  readonly icon?: ReactNode
  readonly tone?: Tone
  /**
   * A number set inside a panel is drawn without a card of its own: a panel is already a
   * surface, and a card inside a card doubles the edge and the shadow.
   */
  readonly bare?: boolean
}

const toneOfIcon: Record<Tone, string> = {
  success: "bg-success/10 text-success-text",
  error: "bg-destructive/10 text-destructive",
  warning: "bg-warning/10 text-warning-text",
  processing: "bg-info/10 text-info-text",
  neutral: "bg-muted text-muted-foreground",
}

/** One number a page leads with: its name above it, large, with what it measures beside it. */
export function StatCard({
  label,
  value,
  icon,
  tone = "neutral",
  bare = false,
}: StatCardProps): ReactElement {
  return (
    <Card
      className={cn(
        "flex items-start gap-3 p-4",
        bare && "border-transparent bg-muted/50 shadow-none",
      )}
    >
      {icon !== undefined && (
        <span
          aria-hidden="true"
          className={cn(
            "flex size-9 shrink-0 items-center justify-center rounded-lg [&_svg]:size-[18px]",
            toneOfIcon[tone],
          )}
        >
          {icon}
        </span>
      )}
      <div className="flex min-w-0 flex-col gap-0.5">
        <p className="truncate text-xs font-medium text-muted-foreground">{label}</p>
        <p className="text-2xl leading-7 font-semibold tracking-tight whitespace-nowrap text-foreground tabular-nums">
          {value}
        </p>
      </div>
    </Card>
  )
}

export interface DataTableColumn {
  /** The column's name, as the header shows it. */
  readonly label: string
  /** Classes for the column's header cell — a width hint, an alignment. */
  readonly className?: string
}

/** One column: its name alone, or its name with the classes its header carries. */
export type DataTableColumnLike = string | DataTableColumn

export interface DataTableProps {
  /** The table's name: read in place of a caption. */
  readonly caption: string
  /** Classes of the table's own card: the wrapper that scrolls it sideways on a narrow page. */
  readonly className?: string
  /** Classes of the table itself, for a rule of a page that is about the table alone (its least width). */
  readonly tableClassName?: string
  /** The names of the columns, in order; the page gives the rows. */
  readonly columns: readonly DataTableColumnLike[]
  /** The table sits edge-to-edge inside a panel that already draws the hairline:
   * no card of its own. */
  readonly bare?: boolean
  /** The rows, each a `tr` of as many cells as there are columns. */
  readonly children: ReactNode
}

/** A table of records: its columns named once, its rows given by the page. */
export function DataTable({
  caption,
  columns,
  className,
  tableClassName,
  bare = false,
  children,
}: DataTableProps): ReactElement {
  return (
    <div
      className={cn(
        "min-w-0 overflow-x-auto",
        !bare && "rounded-xl border border-border bg-card shadow-card",
        className,
      )}
    >
      <table className={cn("console-table w-full border-collapse text-left", tableClassName)}>
        <caption className="visually-hidden">{caption}</caption>
        <thead>
          <tr className="border-b border-border">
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

export interface DescriptionItem {
  readonly label: string
  readonly content: ReactNode
  /** The row's own key, when a page builds rows whose labels can collide. Left out, the label is. */
  readonly key?: string
}

/** A record's fields, each with its name: a term and its value, set in two columns. */
export function DescriptionList({
  items,
  className,
}: {
  readonly items: readonly DescriptionItem[]
  readonly className?: string
}): ReactElement {
  return (
    <dl
      className={cn(
        "description-list grid grid-cols-[max-content_minmax(0,1fr)] gap-x-6 gap-y-2.5 text-sm",
        className,
      )}
    >
      {items.map((item) => (
        <Fragment key={item.key ?? item.label}>
          <dt>{item.label}</dt>
          <dd className="text-foreground">{item.content}</dd>
        </Fragment>
      ))}
    </dl>
  )
}
