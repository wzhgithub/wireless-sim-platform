/**
 * What a person types into: a one-line field, a field for a password, and a field of
 * several lines. Each is the browser's own control, drawn as the reference pages draw one — white,
 * with the hairline of a control and corners of 9px — and keeps its name: a label that names it by
 * `id` still does.
 */

import { Eye, EyeOff } from "lucide-react"
import { forwardRef } from "react"
import type { ComponentProps, ReactElement, ReactNode } from "react"
import { useState } from "react"
import { cn } from "../lib/utils"

/** A field whose draft is not acceptable is marked in red, and one that warns in orange. */
export type FieldStatus = "error" | "warning"

// A field's own `prefix` is the browser's attribute of that name left out: here it is something
// drawn before the text.
export interface InputProps extends Omit<ComponentProps<"input">, "ref" | "prefix"> {
  /** Something drawn before the text, an icon as a rule, inside the field. */
  readonly prefix?: ReactNode
  /** Something drawn after the text, inside the field. */
  readonly suffix?: ReactNode
  readonly status?: FieldStatus
}

const fieldClasses = [
  "h-9 w-full min-w-0 rounded-control border border-input bg-card px-3 py-1 text-control text-foreground shadow-xs transition-colors",
  "placeholder:text-muted-foreground",
  "disabled:cursor-not-allowed disabled:opacity-50",
  "aria-invalid:border-destructive aria-invalid:ring-destructive/20",
  "[appearance:textfield] [&::-webkit-inner-spin-button]:appearance-none [&::-webkit-outer-spin-button]:appearance-none",
]

const statusClasses: Record<FieldStatus, string> = {
  error: "border-destructive ring-destructive/20",
  warning: "border-warning ring-warning/20",
}

/** A one-line field. */
export const Input = forwardRef<HTMLInputElement, InputProps>(function Input(
  { className, type, prefix, suffix, status, ...props },
  ref,
): ReactElement {
  if (prefix === undefined && suffix === undefined) {
    return (
      <input
        ref={ref}
        type={type}
        className={cn(fieldClasses, status !== undefined && statusClasses[status], className)}
        {...props}
      />
    )
  }
  return (
    <div className={cn("relative", className)}>
      {prefix !== undefined && (
        <span
          aria-hidden="true"
          className="pointer-events-none absolute top-1/2 left-3 flex -translate-y-1/2 items-center text-muted-foreground [&_svg]:size-4"
        >
          {prefix}
        </span>
      )}
      <input
        ref={ref}
        type={type}
        className={cn(
          fieldClasses,
          prefix !== undefined && "pl-9",
          suffix !== undefined && "pr-9",
          status !== undefined && statusClasses[status],
        )}
        {...props}
      />
      {suffix !== undefined && (
        <span
          className="pointer-events-none absolute top-1/2 right-3 flex -translate-y-1/2 items-center text-muted-foreground [&_svg]:size-4 [&_button]:pointer-events-auto"
        >
          {suffix}
        </span>
      )}
    </div>
  )
})

export interface PasswordInputProps extends Omit<ComponentProps<"input">, "type" | "prefix"> {
  /** Something drawn before the text, inside the field. */
  readonly prefix?: ReactNode
}

/**
 * A field for a password: what is typed is hidden, and a button beside it shows it. The
 * button is drawn and named of itself, so that the field stays the one control its label names.
 */
export function PasswordInput({ className, prefix, ...props }: PasswordInputProps): ReactElement {
  const [shown, setShown] = useState(false)
  return (
    <Input
      type={shown ? "text" : "password"}
      prefix={prefix}
      className={className}
      {...props}
      suffix={
        <button
          type="button"
          aria-label={shown ? "隐藏口令" : "显示口令"}
          aria-pressed={shown ? "true" : "false"}
          onClick={() => setShown((previous) => !previous)}
          className="pointer-events-auto flex cursor-pointer items-center rounded-sm text-muted-foreground hover:text-foreground"
        >
          {shown ? <EyeOff /> : <Eye />}
        </button>
      }
    />
  )
}

export interface TextAreaProps extends ComponentProps<"textarea"> {
  /** The smallest the field is, in lines of text. */
  readonly lines?: number
}

/** A field of several lines. */
export const TextArea = forwardRef<HTMLTextAreaElement, TextAreaProps>(function TextArea(
  { className, lines = 4, ...props },
  ref,
): ReactElement {
  return (
    <textarea
      ref={ref}
      className={cn(
        "flex w-full min-w-0 rounded-control border border-input bg-card px-3 py-2 text-control leading-5 text-foreground shadow-xs transition-colors placeholder:text-muted-foreground disabled:cursor-not-allowed disabled:opacity-50 aria-invalid:border-destructive aria-invalid:ring-destructive/20",
        className,
      )}
      rows={lines}
      {...props}
    />
  )
})
