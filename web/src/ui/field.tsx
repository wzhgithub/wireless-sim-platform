/**
 * The fields a form is made of, each with its name: a drop-down list, a control with its label
 * above it, a yes-or-no, a choice among a few, and the file a person uploads.
 *
 * Each is the browser's own control where there is one — a list whose options are addressed by
 * their values, a box, a radio, a file chooser — so that a keyboard, a screen reader and a test all
 * reach it the same way.
 */

import { ChevronDown, FileText, Upload } from "lucide-react"
import { cloneElement, useId, useRef, useState } from "react"
import type { ComponentProps, ReactElement } from "react"
import { cn } from "../lib/utils"
import { Button } from "./button"

export interface SelectBoxProps extends ComponentProps<"select"> {
  readonly className?: string
}

/** A drop-down list: the browser's own, drawn as an input is, with the console's arrow. */
export function SelectBox({ className, children, ...props }: SelectBoxProps): ReactElement {
  return (
    <span className={cn("relative inline-flex w-full", className)}>
      <select
        className="h-9 w-full min-w-0 cursor-pointer appearance-none rounded-control border border-input bg-card py-1 pr-9 pl-3 text-control text-foreground shadow-xs transition-colors disabled:cursor-not-allowed disabled:opacity-50 aria-invalid:border-destructive aria-invalid:ring-destructive/20"
        {...props}
      >
        {children}
      </select>
      <ChevronDown
        aria-hidden="true"
        className="pointer-events-none absolute top-1/2 right-3 size-4 -translate-y-1/2 text-muted-foreground"
      />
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
    <div className={cn("flex min-w-0 flex-col gap-1.5", className)}>
      <label className="text-control font-medium text-foreground" htmlFor={id}>
        {label}
      </label>
      {cloneElement(children, hint !== undefined ? { id, "aria-describedby": hintId } : { id })}
      {hint !== undefined && (
        <p id={hintId} className="text-xs leading-5 text-muted-foreground">
          {hint}
        </p>
      )}
    </div>
  )
}

export interface CheckFieldProps {
  /** The box's name, set beside it. */
  readonly label: string
  readonly checked: boolean
  readonly onChange: (checked: boolean) => void
  readonly disabled?: boolean
}

/** One yes-or-no choice: the browser's own box, named by its text. */
export function CheckField({ label, checked, onChange, disabled }: CheckFieldProps): ReactElement {
  return (
    <label className="inline-flex cursor-pointer items-center gap-2 text-sm text-foreground has-disabled:cursor-not-allowed has-disabled:opacity-50">
      <input
        type="checkbox"
        className="size-4 shrink-0 rounded-[4px] accent-control"
        checked={checked}
        disabled={disabled}
        onChange={(event) => onChange(event.target.checked)}
      />
      {label}
    </label>
  )
}

export interface RadioChoiceOption<Value extends string> {
  readonly value: Value
  /** What the choice is called — the name its radio answers to. */
  readonly label: string
  /** One sentence under the choice on what it means. */
  readonly description?: string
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

/** A choice among a small set: a fieldset whose legend names the group, one radio for each. */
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
    <fieldset className="flex min-w-0 flex-col gap-2 has-disabled:opacity-50">
      <legend className="mb-2 text-sm font-medium text-foreground">{legend}</legend>
      <div className="flex flex-col gap-2">
        {options.map((option) => (
          <label
            key={option.value}
            className={cn(
              "flex cursor-pointer items-start gap-2.5 rounded-control border border-border px-3 py-2.5 text-sm transition-colors",
              option.value === value
                ? "border-input-hover bg-link-soft text-foreground"
                : "bg-card text-foreground hover:bg-accent",
            )}
          >
            <input
              type="radio"
              className="mt-0.5 size-4 shrink-0 accent-control"
              name={name}
              value={option.value}
              checked={option.value === value}
              disabled={disabled}
              onChange={(event) => onChange(event.target.value as Value)}
            />
            <span className="flex min-w-0 flex-col gap-0.5">
              <span className="font-medium">{option.label}</span>
              {option.description !== undefined && (
                <span className="text-xs leading-5 text-muted-foreground">{option.description}</span>
              )}
            </span>
          </label>
        ))}
      </div>
      {hint !== undefined && <p className="text-xs leading-5 text-muted-foreground">{hint}</p>}
    </fieldset>
  )
}

export interface FileFieldProps {
  /** The field's label: it names the field for the reader and the tests. */
  readonly label: string
  /** Which files the chooser offers, as the `accept` attribute does. */
  readonly accept?: string
  readonly className?: string
  readonly onFile: (file: File) => void
  /**
   * The file's name the label shows, for a page that owns that fact: `null` shows nothing
   * (nothing chosen, or the page took the choice back), a string shows that name. Left out, the
   * field keeps its own record of the last file a chooser handed over.
   */
  readonly fileName?: string | null
}

/**
 * A labelled field for a file: a button that opens the browser's file chooser, and the chosen
 * file's name beside it. The chooser's own input is the field's control — kept in the layout,
 * out of sight and out of the order of the keyboard (the button is the keyboard's way in) —
 * because the chooser and a test's upload both address the input itself.
 */
export function FileField({ label, accept, className, onFile, fileName }: FileFieldProps): ReactElement {
  const id = useId()
  const input = useRef<HTMLInputElement | null>(null)
  const [chosenName, setChosenName] = useState<string | null>(null)
  const shownName = fileName !== undefined ? fileName : chosenName
  return (
    <div className={cn("flex min-w-0 flex-col gap-1.5", className)}>
      <label className="text-control font-medium text-foreground" htmlFor={id}>
        {label}
      </label>
      <input
        ref={input}
        id={id}
        className="visually-hidden"
        type="file"
        accept={accept}
        tabIndex={-1}
        onChange={(event) => {
          const file = event.target.files?.[0]
          if (file !== undefined) {
            setChosenName(file.name)
            onFile(file)
          }
          // The same file can be chosen again: the chooser would otherwise stay silent about a
          // second pick of the name it already holds.
          event.target.value = ""
        }}
      />
      <div className="flex min-w-0 flex-wrap items-center gap-2.5">
        <Button
          variant="outline"
          icon={shownName === null ? <Upload /> : <FileText />}
          onClick={() => input.current?.click()}
        >
          选择文件…
        </Button>
        {shownName !== null && (
          <span className="inline-flex min-w-0 max-w-full items-center gap-1.5 rounded-tag bg-muted px-2 py-1 text-xs text-secondary-foreground">
            <FileText aria-hidden="true" className="size-3.5 shrink-0" />
            <span className="truncate font-mono">
              已选择：
              {shownName}
            </span>
          </span>
        )}
      </div>
    </div>
  )
}
