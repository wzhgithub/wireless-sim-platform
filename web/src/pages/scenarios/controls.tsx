/**
 * Small labelled controls and section shells the 场景 page's panels share.
 *
 * Every control is one labelled form field, drawn in the console's design. Text and number
 * fields commit their value as the user types — a number field commits whenever its draft
 * parses, and shows a sentence in text when it does not, so an invalid draft is never silently
 * dropped. The section shells are named regions, which the tests use to address one panel's
 * fields at a time.
 */

import { useEffect, useId, useState } from "react"
import type { ReactElement, ReactNode } from "react"
import { ChevronDown } from "lucide-react"
import { Button, Input, LabeledField, Panel, SelectBox } from "../../ui/kit"
import { cn } from "../../lib/utils"

export interface SelectOption {
  readonly value: string
  readonly label: string
}

/**
 * Reads the file a file input hands the page as text, through `FileReader`:
 * it works in every browser and in the test browser, where `File.text()` is
 * not implemented.
 */
export function readTextFile(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(typeof reader.result === "string" ? reader.result : "")
    reader.onerror = () => reject(reader.error ?? new Error("the file could not be read"))
    reader.readAsText(file)
  })
}

/**
 * A named card of the page: one panel with its heading. A collapsible card adds a chevron to its
 * heading row: folded, only the heading row shows. The folded content stays where it was — it is
 * hidden in place, not unmounted — so a folded panel keeps its state and asks the gateway nothing
 * new when it unfolds.
 */
export function Card({
  label,
  className,
  children,
  collapsible = false,
  open: openProp,
  onOpenChange,
}: {
  label: string
  className?: string
  children: ReactNode
  /** The card folds: a chevron in its heading row shows and hides its content. */
  collapsible?: boolean
  /** Whether the content shows. Left out, the card keeps its own answer. */
  open?: boolean
  onOpenChange?(open: boolean): void
}): ReactElement {
  const contentId = useId()
  const [openState, setOpenState] = useState(true)
  const open = openProp ?? openState
  if (!collapsible) {
    return (
      <Panel label={label} className={className}>
        {children}
      </Panel>
    )
  }
  return (
    <Panel
      label={label}
      className={className}
      flush
      extra={
        <Button
          variant="ghost"
          size="icon-sm"
          aria-label={open ? `收起${label}` : `展开${label}`}
          aria-expanded={open}
          aria-controls={contentId}
          onClick={() => {
            const next = !open
            setOpenState(next)
            onOpenChange?.(next)
          }}
        >
          <ChevronDown aria-hidden="true" className={cn("transition-transform", open && "rotate-180")} />
        </Button>
      }
    >
      <div id={contentId} hidden={!open} className="flex min-w-0 flex-col gap-4 px-5 pb-5">
        {children}
      </div>
    </Panel>
  )
}

/**
 * A card of the editor's rail that folds. It shows what it holds, as the rail always did, until
 * the reader folds it by its chevron; and it unfolds by itself when the thing it edits becomes the
 * one being worked on. Whether it is folded is the HTML `hidden` attribute, so that a test sees
 * what a browser shows.
 */
export function FoldCard({
  label,
  active,
  className,
  children,
}: {
  label: string
  /** Whether the thing this card edits is selected just now: the card then unfolds. */
  active: boolean
  className?: string
  children: ReactNode
}): ReactElement {
  const [open, setOpen] = useState(true)
  useEffect(() => {
    if (active) {
      setOpen(true)
    }
  }, [active])
  return (
    <Card label={label} className={className} collapsible open={open} onOpenChange={setOpen}>
      {children}
    </Card>
  )
}

/**
 * A group inside a card: a plain card — one hairline, its name written inside it — not a card
 * with a second title bar. It stays a named region, which the tests address one panel at a time.
 */
export function SubCard({ label, children }: { label: string; children: ReactNode }): ReactElement {
  return (
    <section
      aria-label={label}
      className="flex min-w-0 flex-col gap-3 rounded-lg border border-border bg-muted/40 p-4"
    >
      <h3 className="text-xs leading-5 font-semibold text-muted-foreground">{label}</h3>
      {children}
    </section>
  )
}

/**
 * A one-line text field that commits as the user types. A field that only
 * shows a value (a disabled display field) passes no `onCommit`.
 */
export function TextField({
  label,
  value,
  onCommit,
  disabled,
}: {
  label: string
  value: string
  onCommit?(value: string): void
  disabled?: boolean
}): ReactElement {
  return (
    <LabeledField label={label}>
      <Input
        type="text"
        value={value}
        disabled={disabled}
        onChange={(event) => {
          if (onCommit !== undefined) {
            onCommit(event.target.value)
          }
        }}
      />
    </LabeledField>
  )
}

/**
 * A number field that commits whenever its draft settles to a number it can
 * vouch for, and reports a draft it cannot in text (`aria-invalid` plus one
 * sentence).
 *
 * An empty draft of a field the document gives no value for reads as untouched:
 * the panel opens looking fillable, not invalid. A draft that will not commit
 * otherwise — text that is no number, a number below `min`, or an emptied
 * field the document still gives a value for — is reported.
 *
 * A page that must refuse to send while a field is unsettled listens to
 * `onSettledChange`: an unsettled field commits nothing, so the page's own
 * state still holds the last committed number and would send it behind the
 * field's error unless the page refuses on its own.
 *
 * The error sentence sits outside the label, which stays the same so that the field can be found
 * by its label while the draft is invalid.
 */
/**
 * Whether a draft settles to a number the field can vouch for: a finite number
 * at or above `min`, and a whole number when a whole-number `step` asks one.
 * One rule for the field's settled state and for what a keystroke commits.
 */
function settlesToNumber(text: string, min: number | undefined, wholeStep: boolean): boolean {
  const candidate = Number(text)
  return (
    text.trim() !== "" &&
    Number.isFinite(candidate) &&
    (min === undefined || candidate >= min) &&
    (!wholeStep || Number.isInteger(candidate))
  )
}

export function NumberField({
  label,
  value,
  onCommit,
  disabled,
  min,
  step,
  onSettledChange,
}: {
  label: string
  value: number | undefined
  onCommit(value: number): void
  disabled?: boolean
  /** The least value the field accepts; a smaller draft is reported and commits nothing. */
  min?: number
  /** The input's step; a whole-number step also asks for a whole number. */
  step?: number
  /** Reports whether the draft settles to a value the form can send. */
  onSettledChange?(settled: boolean): void
}): ReactElement {
  const id = useId()
  const [draft, setDraft] = useState(value === undefined ? "" : String(value))
  useEffect(() => {
    setDraft(value === undefined ? "" : String(value))
  }, [value])
  const parsed = Number(draft)
  const empty = draft.trim() === ""
  const untouched = empty && value === undefined
  const wholeStep = step !== undefined && Number.isInteger(step)
  const finite = Number.isFinite(parsed)
  const inRange = min === undefined || parsed >= min
  const valid = settlesToNumber(draft, min, wholeStep)
  const settled = valid || untouched
  useEffect(() => {
    onSettledChange?.(settled)
    // What is reported is `settled` alone: a callback the parent re-makes each
    // render is called again with the same boolean, which changes nothing.
  }, [settled, onSettledChange])
  const message = empty || !finite
    ? "请输入一个数字。"
    : !inRange
      ? wholeStep
        ? `请输入不小于 ${min} 的整数。`
        : `请输入不小于 ${min} 的数字。`
      : "请输入一个整数。"
  return (
    <div className="flex min-w-0 flex-col gap-1.5">
      <label className="text-sm font-medium text-foreground" htmlFor={id}>
        {label}
      </label>
      <Input
        id={id}
        type="number"
        min={min}
        step={step !== undefined ? step : "any"}
        value={draft}
        disabled={disabled}
        status={settled ? undefined : "error"}
        aria-invalid={settled ? undefined : "true"}
        onChange={(event) => {
          setDraft(event.target.value)
          if (settlesToNumber(event.target.value, min, wholeStep)) {
            onCommit(Number(event.target.value))
          }
        }}
      />
      {settled ? null : <p className="text-xs leading-5 text-destructive">{message}</p>}
    </div>
  )
}

/** A select field; an optional leading blank option stands for "nothing chosen". */
export function SelectField({
  label,
  value,
  options,
  onCommit,
  disabled,
  blankLabel,
}: {
  label: string
  value: string
  options: readonly SelectOption[]
  onCommit(value: string): void
  disabled?: boolean
  blankLabel?: string
}): ReactElement {
  return (
    <LabeledField label={label}>
      <SelectBox
        value={value}
        disabled={disabled}
        onChange={(event) => onCommit(event.target.value)}
      >
        {blankLabel !== undefined && <option value="">{blankLabel}</option>}
        {options.map((option) => (
          <option key={option.value} value={option.value}>
            {option.label}
          </option>
        ))}
      </SelectBox>
    </LabeledField>
  )
}
