/**
 * The console's own small set of parts, built on the component library: the shapes every page is
 * made of — a page's heading, a named panel, a table, a list of labelled values, a status, a
 * field with its label, the small choices a form asks (a drop-down, a radio group, a
 * yes-or-no), the file a user uploads, the alert that carries a refused request, and the
 * buttons and links between pages.
 *
 * A page takes its parts from here and not from the library directly, so that the console keeps
 * one look and one set of habits. Each part keeps the names and roles the tests address: a panel
 * is a named region with a heading, a table is a table with column headers, a field's label names
 * its control, and a button's name is its text.
 */

import { cloneElement, useId, useRef, useState } from "react"
import type { ButtonProps } from "antd"
import { DownOutlined, ExclamationCircleFilled } from "@ant-design/icons"
import { Button as AntButton, Card, Checkbox, Radio, Tag } from "antd"
import { Fragment } from "react"
import type { ComponentProps, ReactElement, ReactNode } from "react"
import { Link } from "react-router-dom"
import "./kit.css"

function withClass(base: string, extra?: string): string {
  return extra === undefined ? base : `${base} ${extra}`
}

// ---------------------------------------------------------------------------
// the page
// ---------------------------------------------------------------------------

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
    <header className="page-header">
      <div className="page-header-text">
        <h1 className="page-title">{title}</h1>
        {description !== undefined && <p className="page-description">{description}</p>}
      </div>
      {extra !== undefined && <div className="page-header-extra">{extra}</div>}
    </header>
  )
}

export interface PanelProps {
  /** The panel's name: its heading, and the name of the region it is. */
  readonly label: string
  /** The level of its heading: the second inside a page, the third inside another panel. */
  readonly level?: 2 | 3
  /** What the panel offers to do, set at the end of its heading's line. */
  readonly extra?: ReactNode
  readonly className?: string
  readonly children: ReactNode
}

/** A named panel of a page: one card with its heading. */
export function Panel({ label, level = 2, extra, className, children }: PanelProps): ReactElement {
  const Heading = level === 3 ? "h3" : "h2"
  return (
    <section aria-label={label} className={withClass("panel", className)}>
      <Card
        title={<Heading className="panel-title">{label}</Heading>}
        extra={extra}
        styles={{ header: { minHeight: 0 }, body: { paddingTop: 16 } }}
      >
        {children}
      </Card>
    </section>
  )
}

/** A group of statistics side by side: the numbers a page leads with. */
export function StatGrid({
  children,
  className,
}: {
  readonly children: ReactNode
  readonly className?: string
}): ReactElement {
  return <div className={withClass("console-stats", className)}>{children}</div>
}

export interface StatCardProps {
  readonly label: string
  /** The number as the page writes it for reading: "97.3%", "12.35 dB", "1,000". */
  readonly value: string
}

/** One number a page leads with: its name above it, large and set on a card. */
export function StatCard({ label, value }: StatCardProps): ReactElement {
  return (
    <Card className="stat-card" size="small">
      <div className="stat-label">{label}</div>
      <div className="stat-value">{value}</div>
    </Card>
  )
}

// ---------------------------------------------------------------------------
// what a page lists
// ---------------------------------------------------------------------------

export interface DataTableProps {
  /** The table's name: read in place of a caption. */
  readonly caption: string
  /** The names of the columns, in order; the page gives the rows. */
  readonly columns: readonly string[]
  readonly className?: string
  /** The rows, each a `tr` of as many cells as there are columns. */
  readonly children: ReactNode
}

/** A table of records: its columns named once, its rows given by the page. */
export function DataTable({ caption, columns, className, children }: DataTableProps): ReactElement {
  return (
    <div className="console-table-wrap">
      <table className={withClass("console-table", className)}>
        <caption className="visually-hidden">{caption}</caption>
        <thead>
          <tr>
            {columns.map((column, index) => (
              // The column's place goes into the key: a table may name two columns alike
              // (a sweep parameter whose path is a column's own name), and React keeps
              // duplicates apart by the key alone.
              <th key={`${index}-${column}`} scope="col">
                {column}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>{children}</tbody>
      </table>
    </div>
  )
}

export interface DescriptionItem {
  readonly label: string
  readonly content: ReactNode
  /**
   * The row's own key, when a page builds rows whose labels can collide (a
   * record's detail keys mapped onto their labels). Left out, the label is
   * the key.
   */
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
    <dl className={withClass("description-list", className)}>
      {items.map((item) => (
        <Fragment key={item.key ?? item.label}>
          <dt>{item.label}</dt>
          <dd>{item.content}</dd>
        </Fragment>
      ))}
    </dl>
  )
}

export type Tone = "success" | "error" | "warning" | "processing" | "neutral"

const TONE_COLOURS: Readonly<Record<Tone, string>> = {
  success: "success",
  error: "error",
  warning: "warning",
  processing: "processing",
  neutral: "default",
}

/** The state of a thing — a job, a user — in a word on a ground of its colour. */
export function StatusTag({ tone, children }: { tone: Tone; children: ReactNode }): ReactElement {
  return (
    <Tag className="status-tag" color={TONE_COLOURS[tone]} variant="filled">
      {children}
    </Tag>
  )
}

// ---------------------------------------------------------------------------
// acting and going
// ---------------------------------------------------------------------------

/**
 * A button. Two Chinese characters are shown as they are written: the library otherwise sets a
 * space between them, which would change the name a screen reader, and a test, meets.
 */
export function Button({
  autoInsertSpace = false,
  ...props
}: ButtonProps): ReactElement {
  return <AntButton autoInsertSpace={autoInsertSpace} {...props} />
}

type TextLinkProps = Omit<ComponentProps<typeof Link>, "className"> & { readonly className?: string }

/** A link to another page of the console. */
export function TextLink({ className, ...props }: TextLinkProps): ReactElement {
  return <Link className={withClass("text-link", className)} {...props} />
}

type TextAnchorProps = Omit<ComponentProps<"a">, "className"> & { readonly className?: string }

/** A link to a file the gateway serves: a download. */
export function TextAnchor({ className, ...props }: TextAnchorProps): ReactElement {
  return <a className={withClass("text-link", className)} {...props} />
}

export interface SelectBoxProps extends Omit<ComponentProps<"select">, "className"> {
  readonly className?: string
}

/**
 * A drop-down list: the browser's own, which keeps its options addressable by value for a
 * keyboard and for a test, drawn as the library draws an input — its arrow is the console's.
 */
export function SelectBox({ className, children, ...props }: SelectBoxProps): ReactElement {
  return (
    <span className={withClass("console-select", className)}>
      <select {...props}>{children}</select>
      <span className="console-select-arrow" aria-hidden="true">
        <DownOutlined />
      </span>
    </span>
  )
}

export interface LabeledFieldProps {
  readonly label: string
  /** One sentence under the field on how to fill it; the field carries it as its description. */
  readonly hint?: string
  readonly className?: string
  /** The control itself: its label names it, whichever control it is. */
  readonly children: ReactElement<{ readonly id?: string; readonly "aria-describedby"?: string }>
}

/** A control with its label above it: the label names the control. */
export function LabeledField({ label, hint, className, children }: LabeledFieldProps): ReactElement {
  const id = useId()
  const hintId = useId()
  return (
    <div className={withClass("console-field", className)}>
      <label className="console-field-label" htmlFor={id}>
        {label}
      </label>
      {cloneElement(children, hint !== undefined ? { id, "aria-describedby": hintId } : { id })}
      {hint !== undefined && (
        <p id={hintId} className="console-field-hint">
          {hint}
        </p>
      )}
    </div>
  )
}

// ---------------------------------------------------------------------------
// the small choices a form asks
// ---------------------------------------------------------------------------

export interface RadioChoiceOption<Value extends string> {
  readonly value: Value
  /** What the choice is called — the name its radio answers to. */
  readonly label: string
}

export interface RadioChoiceProps<Value extends string> {
  /** The choice's name: its legend, and the name of the group it is. */
  readonly legend: string
  /** The name the group's inputs share, for the browser's own form reading. */
  readonly name: string
  readonly value: Value
  readonly options: readonly RadioChoiceOption<Value>[]
  readonly onChange: (value: Value) => void
  /** One sentence under the choice on how to read it. */
  readonly hint?: string
  readonly disabled?: boolean
}

/**
 * A choice among a small set: a fieldset with a legend naming the group, the library's own
 * radios one per line, each named by its label, and an optional hint under it.
 */
export function RadioChoice<Value extends string>({
  legend,
  name,
  value,
  options,
  onChange,
  hint,
  disabled = false,
}: RadioChoiceProps<Value>): ReactElement {
  return (
    <fieldset className="radio-choice">
      <legend className="console-field-label">{legend}</legend>
      <Radio.Group
        name={name}
        value={value}
        onChange={(event) => onChange(event.target.value as Value)}
        disabled={disabled}
      >
        {options.map((option) => (
          <Radio key={option.value} value={option.value}>
            {option.label}
          </Radio>
        ))}
      </Radio.Group>
      {hint !== undefined && <p className="console-field-hint">{hint}</p>}
    </fieldset>
  )
}

export interface CheckFieldProps {
  /** The box's name, set beside it. */
  readonly label: string
  readonly checked: boolean
  readonly onChange: (checked: boolean) => void
  readonly disabled?: boolean
}

/** One yes-or-no choice: the library's own checkbox, named by its text. */
export function CheckField({ label, checked, onChange, disabled }: CheckFieldProps): ReactElement {
  return (
    <Checkbox checked={checked} disabled={disabled} onChange={(event) => onChange(event.target.checked)}>
      {label}
    </Checkbox>
  )
}

// ---------------------------------------------------------------------------
// the file a user uploads
// ---------------------------------------------------------------------------

export interface FileFieldProps {
  /** The field's label: it names the field for the reader and the tests. */
  readonly label: string
  /** Which files the chooser offers, as the `accept` attribute does. */
  readonly accept?: string
  readonly className?: string
  readonly onFile: (file: File) => void
  /** The file's name the label shows, for a page that owns that fact: `null`
   * shows nothing (nothing chosen, or the page took the choice back), a
   * string shows that name. Left out, the field keeps its own record of the
   * last file a chooser handed over. */
  readonly fileName?: string | null
}

/**
 * A labelled document-upload field: a Button that opens the browser's file
 * chooser, with the chosen file's name beside it. The chooser's own input is
 * the field's control — kept in the layout, visually hidden and out of the
 * tab order (the Button is the keyboard's way in, and it can open the
 * chooser) — because the dialog and `user.upload` both address the input
 * itself.
 */
export function FileField({ label, accept, className, onFile, fileName }: FileFieldProps): ReactElement {
  const id = useId()
  const input = useRef<HTMLInputElement | null>(null)
  const [chosenName, setChosenName] = useState<string | null>(null)
  const shownName = fileName !== undefined ? fileName : chosenName
  return (
    <div className={withClass("console-field", className)}>
      <label className="console-field-label" htmlFor={id}>
        {label}
      </label>
      <input
        ref={input}
        id={id}
        className="file-field-input"
        type="file"
        accept={accept}
        tabIndex={-1}
        onChange={(event) => {
          const file = event.target.files?.[0]
          if (file !== undefined) {
            setChosenName(file.name)
            onFile(file)
          }
          // The same file can be chosen again: the chooser would otherwise
          // stay silent about a second pick of the name it already holds.
          event.target.value = ""
        }}
      />
      <div className="file-field-row">
        <Button onClick={() => input.current?.click()}>选择文件…</Button>
        {shownName !== null && <span className="file-field-name">已选择：{shownName}</span>}
      </div>
    </div>
  )
}

// ---------------------------------------------------------------------------
// what a page says when a request was refused
// ---------------------------------------------------------------------------

/**
 * The frame the console's refusals wear: the warning mark and the body that
 * carries the page's sentences, laid out as the row a notice draws. A refusal
 * puts its own words in the body; the alert form of the frame is AlertNotice,
 * and the shared result views (src/results/RequestStates) dress the same frame.
 */
export function NoticeFrame({ children }: { readonly children: ReactNode }): ReactElement {
  return (
    <>
      <span className="notice-icon" aria-hidden="true">
        <ExclamationCircleFilled />
      </span>
      <div className="notice-body">{children}</div>
    </>
  )
}

export interface AlertNoticeProps {
  /** The page's own sentence(s) about what was refused. */
  readonly children: ReactNode
  /** When given, a 重试 button that calls it, inside the alert. */
  readonly onRetry?: () => void
}

/**
 * A refused request, in one alert: the console's notice frame carrying the
 * page's own sentence and — when there is a way back — its 重试. A page whose
 * reader must hear of the refusal through the page itself keeps one of these;
 * a notice that may wait politely is ErrorNotice's (src/results/RequestStates).
 */
export function AlertNotice({ children, onRetry }: AlertNoticeProps): ReactElement {
  return (
    <div role="alert" className="notice alert-notice">
      <NoticeFrame>{children}</NoticeFrame>
      {onRetry !== undefined && (
        <Button className="alert-notice-action" onClick={onRetry}>
          重试
        </Button>
      )}
    </div>
  )
}
