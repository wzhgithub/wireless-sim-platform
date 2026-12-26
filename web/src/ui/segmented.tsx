/**
 * A segmented control, as the reference pages draw one: a choice among a few, set side by side on
 * a faint track, the chosen one lifted onto white in the accent's colour.
 *
 * It is the browser's own group of radios — a `fieldset` whose legend names the group, one radio
 * for each option, named by its label — so that a keyboard, a screen reader and a test all reach
 * it the way they reach any radio: the arrow keys move, the space bar chooses.
 */

import { useId } from "react"
import type { ReactElement, ReactNode } from "react"
import { cn } from "../lib/utils"

export interface SegmentedOption<Value extends string> {
  readonly value: Value
  /** What the option is called. */
  readonly label: string
  /** An icon before the label. */
  readonly icon?: ReactNode
}

export interface SegmentedControlProps<Value extends string> {
  /** The control's name: its legend, and the name of the group it is. */
  readonly label: string
  readonly value: Value
  readonly options: readonly SegmentedOption<Value>[]
  readonly onChange: (value: Value) => void
  readonly disabled?: boolean
  readonly className?: string
}

/** A choice among a few, side by side: the chosen one on white, the others on the track. */
export function SegmentedControl<Value extends string>({
  label,
  value,
  options,
  onChange,
  disabled = false,
  className,
}: SegmentedControlProps<Value>): ReactElement {
  const name = useId()
  return (
    <fieldset
      disabled={disabled}
      className={cn(
        "flex min-w-0 gap-[3px] rounded-control bg-muted p-1 has-disabled:opacity-50",
        className,
      )}
    >
      <legend className="visually-hidden">{label}</legend>
      {options.map((option) => {
        const chosen = option.value === value
        return (
          <label
            key={option.value}
            className={cn(
              "flex min-h-[30px] min-w-0 flex-1 cursor-pointer items-center justify-center gap-1.5 rounded-chip px-3 text-control font-medium transition-colors select-none",
              // The radio itself is out of sight, so its label wears the ring of the keyboard's way.
              "has-[:focus-visible]:outline-[3px] has-[:focus-visible]:outline-offset-2 has-[:focus-visible]:outline-ring",
              chosen ? "bg-card text-blue-text shadow-xs" : "text-muted-foreground hover:bg-card/60 hover:text-blue-text",
            )}
          >
            <input
              type="radio"
              className="visually-hidden"
              name={name}
              value={option.value}
              checked={chosen}
              disabled={disabled}
              onChange={(event) => onChange(event.target.value as Value)}
            />
            {option.icon !== undefined && (
              <span aria-hidden="true" className="flex shrink-0 items-center [&_svg]:size-4">
                {option.icon}
              </span>
            )}
            <span className="truncate">{option.label}</span>
          </label>
        )
      })}
    </fieldset>
  )
}
