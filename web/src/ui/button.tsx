/**
 * A button, as the reference pages draw one: 38px high, with corners of 9px. The action a page
 * mainly offers is filled in the accent blue; the actions it offers next are white with a
 * hairline; what takes something away is red; and a quiet one stands in a row or at the edge of
 * a page, drawn only when the pointer is on it.
 */

import { cva } from "class-variance-authority"
import type { VariantProps } from "class-variance-authority"
import { Loader2 } from "lucide-react"
import type { ButtonHTMLAttributes, ReactElement, ReactNode } from "react"
import { cn } from "../lib/utils"

export const buttonVariants = cva(
  // The outline is left alone: it is the ring of the keyboard's way through a page, drawn by the
  // stylesheet's base rule when the button is reached by the keyboard.
  "inline-flex shrink-0 cursor-pointer items-center justify-center gap-2 whitespace-nowrap font-medium transition-colors disabled:pointer-events-none disabled:opacity-50 [&_svg]:pointer-events-none [&_svg]:shrink-0 [&_svg:not([class*='size-'])]:size-4",
  {
    variants: {
      variant: {
        default:
          "rounded-control border border-primary bg-primary text-primary-foreground shadow-xs hover:bg-primary-hover",
        destructive:
          "rounded-control border border-destructive bg-destructive text-destructive-foreground shadow-xs hover:brightness-95 dark:hover:brightness-110",
        outline:
          "rounded-control border border-input bg-card text-foreground shadow-xs hover:border-input-hover hover:bg-accent",
        secondary: "rounded-control bg-secondary text-secondary-foreground hover:bg-secondary/70",
        ghost: "rounded-control text-muted-foreground hover:bg-accent hover:text-accent-foreground",
        link: "text-link underline-offset-4 hover:underline",
      },
      size: {
        default: "h-[38px] px-3.5 text-control",
        sm: "h-8 gap-1.5 px-3 text-xs [&_svg:not([class*='size-'])]:size-3.5",
        lg: "h-10 px-6 text-control",
        icon: "size-[38px]",
        "icon-sm": "size-8",
      },
    },
    defaultVariants: { variant: "default", size: "default" },
  },
)

export interface ButtonProps
  extends ButtonHTMLAttributes<HTMLButtonElement>, VariantProps<typeof buttonVariants> {
  /** An icon before the button's text. */
  readonly icon?: ReactNode
  /** The button is at work: it shows that it is, takes no click, and says so to a screen reader. */
  readonly loading?: boolean
}

/**
 * A button. Its type is `button` unless a page says otherwise: only a button that submits a form
 * is made a `submit` one, on purpose.
 */
export function Button({
  className,
  variant,
  size,
  type = "button",
  icon,
  loading = false,
  disabled,
  children,
  ...props
}: ButtonProps): ReactElement {
  const atWork = loading || disabled === true
  return (
    <button
      type={type}
      className={cn(buttonVariants({ variant, size }), className)}
      disabled={atWork}
      aria-busy={loading ? "true" : undefined}
      {...props}
    >
      {loading ? <Loader2 className="animate-spin" aria-hidden="true" /> : icon}
      {children}
    </button>
  )
}
