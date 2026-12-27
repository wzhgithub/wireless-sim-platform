/**
 * A dialog: what the console asks or shows over the page, and the page must answer before it goes
 * on. The page dims and blurs behind it; the dialog stands on white with corners of 18px, its
 * name at the top, what it says in the middle, and what it offers to do at the end on the right.
 *
 * It is the browser's own dialog, opened the modal way: the page behind it cannot be reached
 * while it is open, the Escape key and the keyboard's focus are handled by the browser, and when
 * it closes the focus goes back to what had it.
 */

import { X } from "lucide-react"
import { useEffect, useId, useRef } from "react"
import type { KeyboardEvent, MouseEvent, ReactElement, ReactNode } from "react"
import { cn } from "../lib/utils"
import { Button } from "./button"

export interface DialogProps {
  /** Whether the dialog is open. Closed, it is not on the page at all. */
  readonly open: boolean
  /** The dialog's name: its title, and the name a reader hears for the window. */
  readonly title: string
  /** What closes it: its button, the Escape key, or a click on the dimmed page. */
  readonly onClose: () => void
  /** What the dialog offers to do, set at the end on the right. */
  readonly actions?: ReactNode
  /** One sentence under the title, on what the dialog is for. */
  readonly description?: string
  readonly className?: string
  readonly children: ReactNode
}

/** A dialog over the page. */
export function Dialog({ open, title, onClose, actions, description, className, children }: DialogProps): ReactElement | null {
  const titleId = useId()
  const element = useRef<HTMLDialogElement | null>(null)

  useEffect(() => {
    const dialog = element.current
    if (dialog === null) {
      return
    }
    dialog.showModal()
    // When the dialog is taken off the page, the browser is told it closed, so that the focus
    // goes back to what had it.
    return () => {
      if (dialog.open) {
        dialog.close()
      }
    }
  }, [open])

  if (!open) {
    return null
  }

  const onClick = (event: MouseEvent<HTMLDialogElement>): void => {
    // The dialog's own ground is its backdrop: a click there is a click on the dimmed page.
    if (event.target === event.currentTarget) {
      onClose()
    }
  }

  const onKeyDown = (event: KeyboardEvent<HTMLDialogElement>): void => {
    if (event.key === "Escape") {
      onClose()
    }
  }

  return (
    <dialog
      ref={element}
      aria-labelledby={titleId}
      className={cn("console-dialog w-[min(588px,calc(100vw-32px))] max-h-[90vh] flex-col overflow-auto", className)}
      onCancel={(event) => {
        // The browser would close the dialog on its own; the page that opened it closes it instead,
        // by the same way as the button, so that one place knows whether it is open.
        event.preventDefault()
      }}
      onClick={onClick}
      onKeyDown={onKeyDown}
    >
      <header className="flex items-center justify-between gap-4 border-b border-border px-6 py-4">
        <div className="flex min-w-0 flex-col gap-0.5">
          <h2 id={titleId} className="text-h2 font-heading text-foreground">
            {title}
          </h2>
          {description !== undefined && <p className="text-xs leading-5 text-muted-foreground">{description}</p>}
        </div>
        <Button variant="ghost" size="icon-sm" aria-label="关闭" onClick={onClose}>
          <X />
        </Button>
      </header>
      <div className="flex min-h-0 flex-1 flex-col gap-4 px-6 py-5 text-sm leading-6">{children}</div>
      {actions !== undefined && (
        <footer className="flex flex-wrap items-center justify-end gap-2.5 border-t border-border px-6 py-4">
          {actions}
        </footer>
      )}
    </dialog>
  )
}
