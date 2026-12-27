/**
 * What a page is laid out with, in the manner of the reference pages (ADR-0014): a page's
 * heading, a card and a white panel with its name, set off from the page by a hairline and a soft
 * shadow, the numbers a page leads with on a tint, a table of records, the fields of one record,
 * and a line between two things.
 *
 * Each keeps the names and roles the tests address: a card with its name is a region of that name
 * with a heading, a table is a table with its column headers, and a state is its word in a tag.
 */

import type { HTMLAttributes, ReactElement, ReactNode } from "react"
import { Fragment } from "react"
import { cn } from "../lib/utils"
import type { Tone } from "./status"

/** A card: a white surface set off from the page by a hairline and a soft shadow. */
export function Card({
  className,
  ...props
}: {
  readonly className?: string
  readonly children?: ReactNode
} & Omit<HTMLAttributes<HTMLDivElement>, "className">): ReactElement {
  return <div className={cn("rounded-panel border border-border bg-card text-card-foreground shadow-card", className)} {...props} />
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
  /**
   * A panel drawn inside a drawer that already names it: it draws its content alone, under the
   * drawer's own heading, and keeps its name for a reader only — so that a name is never written
   * twice on one screen. What it offers (`extra`) stands in a row above its content.
   */
  readonly unheaded?: boolean
  readonly children: ReactNode
}

/** A named panel of a page: a white card with its name on a line of its own. A third-level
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
  unheaded = false,
  children,
}: PanelProps): ReactElement {
  const Heading = level === 3 ? "h3" : "h2"
  const quiet = level === 3
  if (unheaded) {
    return (
      <section aria-label={label} className={cn("flex min-w-0 flex-col gap-4", className)}>
        {extra !== undefined && <div className="flex flex-wrap items-center gap-2">{extra}</div>}
        {children}
      </section>
    )
  }
  return (
    <section
      aria-label={label}
      className={cn(
        "flex min-w-0 flex-col overflow-hidden",
        quiet ? "gap-3" : "rounded-panel border border-border bg-card shadow-card",
        className,
      )}
    >
      {/* The band of the panel's name: one line of the title, a hairline under it, and no more room
          than a title takes — a panel's room is for what it holds. */}
      <div
        className={cn(
          "flex min-h-11 flex-wrap items-center justify-between gap-x-4 gap-y-2",
          quiet ? "pr-1" : "border-b border-border px-5 py-2.5",
        )}
      >
        <div className="flex min-w-0 items-center gap-3">
          {icon !== undefined && (
            <span
              aria-hidden="true"
              className="flex size-8 shrink-0 items-center justify-center rounded-tile bg-blue-soft text-blue-text [&_svg]:size-4"
            >
              {icon}
            </span>
          )}
          <div className="flex min-w-0 flex-col gap-0.5">
            <Heading className={cn("font-heading text-foreground", quiet ? "text-h3 pt-1" : "text-h2")}>
              {label}
            </Heading>
            {description !== undefined && (
              <p className="text-xs leading-5 text-muted-foreground">{description}</p>
            )}
          </div>
        </div>
        {extra !== undefined && <div className="flex flex-wrap items-center gap-2">{extra}</div>}
      </div>
      <div className={cn("flex min-w-0 flex-1 flex-col gap-4", !flush && !quiet && "px-5 py-4")}>{children}</div>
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
        <h1 className="text-h1 font-heading tracking-[0.6px] text-foreground">{title}</h1>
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
  /** An icon that stands for the number, beside its name. */
  readonly icon?: ReactNode
  /**
   * What the number says of itself, which is the tint it is drawn on: what is still going is blue,
   * what went right teal, the downlink purple, a warning orange, what went wrong red; a number
   * that is none of these is drawn on white.
   */
  readonly tone?: StatTone
  /**
   * A number set inside a panel is drawn without a card of its own: a panel is already a
   * surface, and a card inside a card doubles the edge and the shadow.
   */
  readonly bare?: boolean
  /**
   * A number a listing counts, as the reference page's status bar counts: its name and then the
   * number at the far end of one line, on a tile a little taller than a control. A listing page
   * puts a row of these between its heading and its list, so the list stays what the page leads
   * with.
   */
  readonly inline?: boolean
  /** Classes of the card's own, for a place that draws it narrower than a page does. */
  readonly className?: string
}

/** A number's tint: a state's, or the downlink's, or none. */
export type StatTone = Tone | "downlink"

/** For each tint, the ground the number is drawn on and the colour of its name and its figures. */
const tintOf: Record<StatTone, readonly [ground: string, word: string]> = {
  processing: ["bg-blue-soft", "text-blue-text"],
  success: ["bg-teal-soft", "text-teal-text"],
  downlink: ["bg-purple-soft", "text-purple-text"],
  warning: ["bg-orange-soft", "text-orange-text"],
  error: ["bg-red-soft", "text-red-text"],
  neutral: ["", "text-foreground"],
}

/**
 * One number a page leads with, as the reference pages draw one: its name in a small line, and
 * beneath it the number itself, large, both on the tint of what the number says — or, when it says
 * nothing in particular, on white with the ink. Inline, the number stands at the end of its name's
 * line instead, on the same tint; where the two do not fit on one line of a narrow card, the number
 * takes a line of its own under the name, whole, rather than pushing past the card or cutting the
 * name to nothing.
 */
export function StatCard({
  label,
  value,
  icon,
  tone = "neutral",
  bare = false,
  inline = false,
  className,
}: StatCardProps): ReactElement {
  const [ground, word] = tintOf[tone]
  const plain = tone === "neutral"
  return (
    <div
      className={cn(
        inline ? "flex min-w-0 flex-wrap items-center justify-between gap-x-3 rounded-tile px-3.5 py-2" : "flex min-w-0 flex-col gap-1 rounded-panel p-4",
        !plain && ground,
        plain &&
          (bare
            ? "bg-muted/60"
            : "border border-border bg-card text-card-foreground shadow-card"),
        className,
      )}
    >
      {/* The name is cut with an ellipsis only where it alone is wider than the card; a name beside its
          number is never cut: the number wraps below first. On its own line, the name never shrinks.
          The ellipsis is drawn by the name's own run: this line is a flex container, which may carry
          an icon beside the name, and a flex container has no inline content of its own to cut. */}
      <p
        className={cn(
          "flex min-w-0 items-center gap-1.5 text-field font-medium",
          !inline && "shrink-0",
          plain ? "text-muted-foreground" : word,
        )}
      >
        {icon !== undefined && (
          <span aria-hidden="true" className="flex shrink-0 items-center [&_svg]:size-[15px]">
            {icon}
          </span>
        )}
        <span className="min-w-0 truncate">{label}</span>
      </p>
      <p className={cn("text-figure font-heading tracking-[-0.6px] whitespace-nowrap", inline && "ml-auto shrink-0", word)}>{value}</p>
    </div>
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
        !bare && "rounded-panel border border-border bg-card shadow-card",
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

export interface DescriptionListProps {
  readonly items: readonly DescriptionItem[]
  readonly className?: string
  /**
   * The fields read as a strip, as the reference page's status bar reads its measures: each value
   * under its name, as many to a line as the window has room for — a record's identity in the
   * height of a line or two, where a two-column list would take a row per field. The fields share
   * the whole line they make: a track with no field in it collapses, so the end of a line of five
   * in a window with room for six is not left empty.
   */
  readonly stacked?: boolean
}

/** A record's fields, each with its name: a term and its value, set in two columns. */
export function DescriptionList({ items, className, stacked = false }: DescriptionListProps): ReactElement {
  return (
    <dl
      className={cn(
        "description-list grid grid-cols-[max-content_minmax(0,1fr)] gap-x-6 gap-y-2.5 text-sm",
        stacked &&
          "is-stacked grid-cols-[repeat(auto-fit,minmax(10rem,1fr))] gap-x-8 gap-y-3 text-field",
        className,
      )}
    >
      {items.map((item) => {
        const pair = (
          <>
            <dt>{item.label}</dt>
            <dd className="text-foreground">{item.content}</dd>
          </>
        )
        // In a strip each pair is one cell of the grid, so the pairs flow into columns.
        return stacked ? (
          <div key={item.key ?? item.label} className="flex min-w-0 flex-col gap-0.5">
            {pair}
          </div>
        ) : (
          <Fragment key={item.key ?? item.label}>{pair}</Fragment>
        )
      })}
    </dl>
  )
}

export interface FormActionsProps extends Omit<HTMLAttributes<HTMLDivElement>, "className"> {
  readonly className?: string
}

/**
 * What a form offers to do, at its foot on the right: its main action last, where a person who has
 * filled the form in looks for it. The main action is the page's to name — this part only places
 * it.
 */
export function FormActions({ className, ...props }: FormActionsProps): ReactElement {
  return <div className={cn("flex w-full min-w-0 flex-wrap items-center justify-end gap-2", className)} {...props} />
}
