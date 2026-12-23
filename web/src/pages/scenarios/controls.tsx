/**
 * Small labelled controls and section shells the 场景 page's panels share.
 *
 * Every control is one labelled form field. Text and number fields commit
 * their value as the user types — a number field commits whenever its draft
 * parses, and shows a sentence in text when it does not, so an invalid draft
 * is never silently dropped. The section shells are named regions, which the
 * tests use to address one panel's fields at a time.
 */

import { useEffect, useState } from "react"
import type { ReactElement, ReactNode } from "react"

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

/** A named card of the page: one panel with its heading. */
export function Card({ label, children }: { label: string; children: ReactNode }): ReactElement {
  return (
    <section aria-label={label} className="scenario-card">
      <h2>{label}</h2>
      {children}
    </section>
  )
}

/** A named group inside a card, for the two halves of an edit panel. */
export function SubCard({ label, children }: { label: string; children: ReactNode }): ReactElement {
  return (
    <section aria-label={label} className="scenario-subcard">
      <h3>{label}</h3>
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
    <label className="scenario-field">
      <span>{label}</span>
      <input
        type="text"
        value={value}
        disabled={disabled}
        onChange={(event) => {
          if (onCommit !== undefined) {
            onCommit(event.target.value)
          }
        }}
      />
    </label>
  )
}

/**
 * A number field that commits whenever its draft is a number, and reports an
 * unparsable draft in text (`aria-invalid` plus one sentence).
 *
 * The error sentence sits beside the label, not inside it: a label's text must
 * stay stable so the field can be found by its label while the draft is invalid.
 */
export function NumberField({
  label,
  value,
  onCommit,
  disabled,
}: {
  label: string
  value: number | undefined
  onCommit(value: number): void
  disabled?: boolean
}): ReactElement {
  const [draft, setDraft] = useState(value === undefined ? "" : String(value))
  useEffect(() => {
    setDraft(value === undefined ? "" : String(value))
  }, [value])
  const parsed = Number(draft)
  const valid = draft.trim() !== "" && Number.isFinite(parsed)
  return (
    <div className="scenario-field">
      <label>
        <span>{label}</span>
        <input
          type="number"
          step="any"
          value={draft}
          disabled={disabled}
          aria-invalid={valid ? undefined : "true"}
          onChange={(event) => {
            setDraft(event.target.value)
            const candidate = Number(event.target.value)
            if (event.target.value.trim() !== "" && Number.isFinite(candidate)) {
              onCommit(candidate)
            }
          }}
        />
      </label>
      {valid ? null : <span className="scenario-field-error">请输入一个数字。</span>}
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
    <label className="scenario-field">
      <span>{label}</span>
      <select
        value={value}
        disabled={disabled}
        onChange={(event) => {
          onCommit(event.target.value)
        }}
      >
        {blankLabel !== undefined && <option value="">{blankLabel}</option>}
        {options.map((option) => (
          <option key={option.value} value={option.value}>
            {option.label}
          </option>
        ))}
      </select>
    </label>
  )
}
