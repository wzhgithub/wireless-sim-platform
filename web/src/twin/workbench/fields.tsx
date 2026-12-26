/**
 * The two controls a person sets a number with on the workbench: a slider, which is committed a
 * moment after it stops moving, and a field, which is committed when it is left.
 *
 * Neither asks whether the person is sure. A slider that is dragged through twenty values makes
 * one edit, not twenty: the value is shown as it moves and sent once it comes to rest. A field is
 * sent when it loses focus or when Enter is pressed in it, and only when what it holds is a
 * number other than the one it started with.
 */

import { useEffect, useRef, useState } from "react"
import type { ReactElement } from "react"
import { Input, LabeledField } from "../../ui/kit"

/** How long a slider rests before its value is sent. */
export const SLIDER_SETTLE_MS = 250

export interface SliderProps {
  readonly label: string
  readonly value: number
  readonly min: number
  readonly max: number
  readonly step: number
  readonly disabled?: boolean
  /** How the value reads beside the slider, with its unit. */
  readonly read?: (value: number) => string
  readonly onCommit: (value: number) => void
}

/** A slider: shown as it moves, and sent once it has come to rest. */
export function Slider({ label, value, min, max, step, disabled = false, read, onCommit }: SliderProps): ReactElement {
  // While the slider is being dragged it shows where it is, not where the scene still has it.
  const [dragging, setDragging] = useState<number | null>(null)
  const timer = useRef<number | null>(null)
  useEffect(
    () => () => {
      if (timer.current !== null) {
        window.clearTimeout(timer.current)
      }
    },
    [],
  )
  const shown = dragging ?? value
  return (
    <LabeledField label={label}>
      <span className="flex items-center gap-3">
        <input
          type="range"
          aria-label={label}
          min={min}
          max={max}
          step={step}
          disabled={disabled}
          value={shown}
          onChange={(event) => {
            const next = Number(event.target.value)
            if (!Number.isFinite(next)) {
              return
            }
            setDragging(next)
            if (timer.current !== null) {
              window.clearTimeout(timer.current)
            }
            timer.current = window.setTimeout(() => {
              timer.current = null
              setDragging(null)
              if (next !== value) {
                onCommit(next)
              }
            }, SLIDER_SETTLE_MS)
          }}
          className="w-full min-w-0 accent-control"
        />
        <output aria-hidden="true" className="min-w-[5rem] text-right text-sm tabular-nums text-foreground">
          {read === undefined ? String(shown) : read(shown)}
        </output>
      </span>
    </LabeledField>
  )
}

export interface NumberFieldProps {
  readonly label: string
  readonly value: number
  readonly step?: number
  readonly disabled?: boolean
  readonly hint?: string
  readonly onCommit: (value: number) => void
}

/** A number that is sent when the field is left or Enter is pressed in it, and only if it changed. */
export function NumberField({ label, value, step = 1, disabled = false, hint, onCommit }: NumberFieldProps): ReactElement {
  const [text, setText] = useState<string | null>(null)
  // A number left in the field is sent once. What was sent is forgotten as soon as the field's
  // value changes — when the gateway refuses the edit and the field goes back, or the edit is undone
  // — so that the same number may be entered again, and is sent again.
  const lastSent = useRef<number | null>(null)
  const shown = useRef(value)
  if (shown.current !== value) {
    shown.current = value
    lastSent.current = null
  }
  const commit = (): void => {
    if (text === null) {
      return
    }
    const next = Number(text)
    setText(null)
    if (!Number.isFinite(next) || next === value || next === lastSent.current) {
      return
    }
    lastSent.current = next
    onCommit(next)
  }
  return (
    <LabeledField label={label} hint={hint}>
      <Input
        type="number"
        inputMode="decimal"
        step={step}
        disabled={disabled}
        value={text ?? value}
        onChange={(event) => setText(event.target.value)}
        onBlur={commit}
        onKeyDown={(event) => {
          if (event.key === "Enter") {
            commit()
          }
        }}
      />
    </LabeledField>
  )
}
