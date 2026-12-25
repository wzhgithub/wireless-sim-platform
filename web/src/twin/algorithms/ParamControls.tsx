/**
 * The controls of an algorithm's parameters (feature 53): one for each parameter the algorithm's
 * schema declares, drawn as its type asks — a slider for a number, a list for a choice among a
 * few, a yes-or-no, a line of text.
 *
 * A slider is the browser's own range control and takes its name from the parameter's, so that a
 * keyboard, a screen reader and a test all reach it the same way. Beside it the value is written,
 * and a number field takes a value more exactly than a slider can: a step of a slider rounds to
 * its own stops, while a research algorithm's parameter may need every decimal.
 */

import { useId } from "react"
import type { ReactElement } from "react"
import { CheckField, Input, LabeledField, SelectBox } from "../../ui/kit"
import { formatMeasure } from "../datacenter/format"
import { onSlider, optionAtValue, optionValueOf, sliderValue } from "./paramSchema"
import type { EnumValue, NumberControl, ParamControl, ParamValues, SelectControl } from "./paramSchema"

/** The choice a list shows for a parameter: the value sent if it is one of the choices, else the default. */
function chosenOf(control: SelectControl, value: unknown): EnumValue {
  return control.options.includes(value as EnumValue) ? (value as EnumValue) : control.defaultValue
}

export interface ParamControlsProps {
  readonly controls: readonly ParamControl[]
  readonly values: ParamValues
  readonly onChange: (name: string, value: unknown) => void
  /** The controls take no input while an algorithm is being run. */
  readonly disabled?: boolean
}

/** One slider with its value written beside it, for a number the schema bounds. */
function NumberParam({ control, value, disabled, onChange }: Omit<ParamControlsProps, "controls" | "values"> & { readonly control: NumberControl; readonly value: unknown }): ReactElement {
  const id = useId()
  const descriptionId = `${id}-description`
  return (
    <div className="flex min-w-0 flex-col gap-1.5">
      <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1">
        <label htmlFor={id} className="text-sm font-medium text-foreground">
          {control.name}
        </label>
        <span className="flex items-center gap-2">
          <output htmlFor={id} className="min-w-8 text-right text-sm leading-5 font-medium tabular-nums text-foreground">
            {formatMeasure(onSlider(control, value))}
          </output>
          <Input
            type="number"
            aria-label={`${control.name} 数值`}
            className="w-24"
            value={typeof value === "number" ? String(value) : ""}
            disabled={disabled}
            onChange={(event) => onChange(control.name, event.target.value === "" ? control.defaultValue : Number(event.target.value))}
          />
        </span>
      </div>
      <input
        id={id}
        type="range"
        min={control.minimum}
        max={control.maximum}
        step={control.step}
        value={sliderValue(control, value)}
        disabled={disabled}
        aria-describedby={control.description === "" ? undefined : descriptionId}
        className="w-full cursor-pointer accent-control"
        onChange={(event) => onChange(control.name, Number(event.target.value))}
      />
      {control.description !== "" && (
        <p id={descriptionId} className="text-xs leading-5 text-muted-foreground">
          {control.description}
        </p>
      )}
    </div>
  )
}

/** The controls of an algorithm's parameters, each named by its parameter. */
export function ParamControls({ controls, values, onChange, disabled = false }: ParamControlsProps): ReactElement {
  return (
    <div className="grid gap-x-6 gap-y-4 sm:grid-cols-2">
      {controls.map((control) => {
        const value = values[control.name]
        switch (control.kind) {
          case "number":
            return <NumberParam key={control.name} control={control} value={value} disabled={disabled} onChange={onChange} />
          case "select":
            return (
              <LabeledField key={control.name} label={control.name} hint={control.description === "" ? undefined : control.description}>
                <SelectBox
                  value={optionValueOf(control, chosenOf(control, value))}
                  disabled={disabled}
                  onChange={(event) => {
                    // The browser's list answers with the option's text; the algorithm is given the choice as its schema declares it.
                    const option = optionAtValue(control, event.target.value)
                    if (option !== null) {
                      onChange(control.name, option)
                    }
                  }}
                >
                  {control.options.map((option) => (
                    <option key={optionValueOf(control, option)} value={optionValueOf(control, option)}>
                      {String(option)}
                    </option>
                  ))}
                </SelectBox>
              </LabeledField>
            )
          case "boolean":
            return (
              <CheckField
                key={control.name}
                label={control.name}
                checked={value === true}
                disabled={disabled}
                onChange={(checked) => onChange(control.name, checked)}
              />
            )
          default:
            return (
              <LabeledField key={control.name} label={control.name} hint={control.description === "" ? undefined : control.description}>
                <Input type="text" value={typeof value === "string" ? value : control.defaultValue} disabled={disabled} onChange={(event) => onChange(control.name, event.target.value)} />
              </LabeledField>
            )
        }
      })}
    </div>
  )
}
