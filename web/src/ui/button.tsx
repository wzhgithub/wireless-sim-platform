/**
 * A button, as shadcn/ui draws one: a near-black or a near-white for what a page mainly offers to
 * do, a bordered one for what it offers next, a red one for what takes something away, and a quiet
 * one for what stands in a row or at the edge of a page.
 */

import { cva } from "class-variance-authority"
import type { VariantProps } from "class-variance-authority"
import { Loader2 } from "lucide-react"
import type { ButtonHTMLAttributes, ReactElement, ReactNode } from "react"
import { cn } from "../lib/utils"

export const buttonVariants = cva(
  "inline-flex shrink-0 cursor-pointer items-center justify-center gap-2 rounded-md whitespace-nowrap text-sm font-medium transition-colors outline-none disabled:pointer-events-none disabled:opacity-50 [&_svg]:pointer-events-none [&_svg]:shrink-0 [&_svg:not([class*='size-'])]:size-4",
  {
    variants: {
      variant: {
        default: "bg-primary text-primary-foreground shadow-xs hover:bg-primary/90",
        destructive:
          "bg-destructive text-destructive-foreground shadow-xs hover:brightness-95 focus-visible:ring-destructive/40 dark:hover:brightness-110",
        outline:
          "border border-input bg-card text-foreground shadow-xs hover:bg-accent hover:text-accent-foreground",
        secondary: "bg-secondary text-secondary-foreground hover:bg-secondary/70",
        ghost: "text-muted-foreground hover:bg-accent hover:text-accent-foreground",
        link: "text-link underline-offset-4 hover:underline",
      },
      size: {
        default: "h-9 px-4 py-2",
        sm: "h-8 gap-1.5 rounded-md px-3 text-xs [&_svg:not([class*='size-'])]:size-3.5",
        lg: "h-10 rounded-md px-6",
        icon: "size-9",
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
