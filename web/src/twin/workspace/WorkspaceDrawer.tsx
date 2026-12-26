/**
 * A drawer of the Twin Workspace: what opens over the scene from a control in the dock or on the
 * scene — the scene library, the action director, the recommendation of stations, the origin of
 * the data, and each page the workspace gathered (ADR-0014: the laboratory page's workflow opens
 * from the scene as panels and drawers).
 *
 * A drawer is not the console's modal dialog: it leaves the scene worked under it, so that a
 * person can still pick a node in the scene while the drawer is open, and it closes by its
 * button, by the Escape key, or — where it takes the whole room — by a press on what is behind
 * it. Its heading is of the second level: the page has one heading of the first level, the
 * workspace's own.
 */

import { useEffect } from "react"
import type { ReactElement, ReactNode } from "react"
import { X } from "lucide-react"
import { Button } from "../../ui/kit"

export interface WorkspaceDrawerProps {
  /** The drawer's name: its heading, and the name a reader hears for it. */
  readonly title: string
  /** One sentence under the name, on what the drawer holds. */
  readonly description?: string
  readonly onClose: () => void
  /** `side`: over the scene from its right edge, the scene kept worked beside it. `wide`: the whole room, as a sheet. */
  readonly size?: "side" | "wide"
  /** What the drawer offers beside its way of closing. */
  readonly extra?: ReactNode
  readonly children: ReactNode
}

/** A drawer over the scene of the workspace. */
export function WorkspaceDrawer({ title, description, onClose, size = "side", extra, children }: WorkspaceDrawerProps): ReactElement {
  // The Escape key closes the drawer, wherever the person's keys are inside it — and the key is
  // the drawer's alone: it is marked as handled, so that the shortcuts of the scene under it (the
  // playback's, which let the chosen node go on Escape) stand down while a drawer is open.
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent): void => {
      if (event.key === "Escape" && !event.defaultPrevented) {
        event.preventDefault()
        onClose()
      }
    }
    document.addEventListener("keydown", onKeyDown)
    return () => document.removeEventListener("keydown", onKeyDown)
  }, [onClose])

  const head = (
    <header className="twin-drawer-head">
      <div className="twin-drawer-title">
        <h2 className="font-heading text-foreground">{title}</h2>
        {description !== undefined && <p>{description}</p>}
      </div>
      <div className="flex shrink-0 items-center gap-2">
        {extra}
        <Button variant="ghost" size="icon-sm" aria-label={`关闭${title}`} onClick={onClose}>
          <X />
        </Button>
      </div>
    </header>
  )

  if (size === "wide") {
    return (
      <div className="twin-drawer twin-drawer-wide">
        {/* The dimmed room behind the sheet: a press on it closes the sheet. */}
        <button type="button" aria-label={`收起${title}`} className="absolute inset-0 cursor-default" onClick={onClose} />
        <div role="dialog" aria-label={title} className="twin-drawer-sheet relative">
          {head}
          <div className="twin-drawer-content">{children}</div>
        </div>
      </div>
    )
  }
  return (
    <div className="twin-drawer twin-drawer-side">
      <div role="dialog" aria-label={title} className="flex min-h-0 flex-1 flex-col">
        {head}
        <div className="twin-drawer-content">{children}</div>
      </div>
    </div>
  )
}
