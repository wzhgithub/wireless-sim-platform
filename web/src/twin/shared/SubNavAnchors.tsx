/**
 * The anchors that lead down a long twin page to each of its sections (feature 75). Each is a
 * link to its section's id, so that it works without a script and names where it goes; a click
 * takes the page there smoothly and moves the keyboard's focus to the section, and the anchor
 * last followed is marked as where the page is.
 */

import { useState } from "react"
import type { ReactElement, MouseEvent } from "react"
import { cn } from "../../lib/utils"

export interface SubNavAnchor {
  /** The id of the section the anchor leads to. */
  readonly id: string
  readonly label: string
}

export interface SubNavAnchorsProps {
  readonly anchors: readonly SubNavAnchor[]
  readonly className?: string
}

/** Takes the page to the section an anchor names, and the keyboard's focus with it. */
function goTo(event: MouseEvent<HTMLAnchorElement>, id: string): void {
  const section = document.getElementById(id)
  if (section === null) {
    // Nothing on the page has that id: the link is left to the browser, as any link to an anchor is.
    return
  }
  event.preventDefault()
  section.scrollIntoView({ behavior: "smooth", block: "start" })
  // A section is not a control, but the keyboard must be able to land on it to carry on from there.
  section.setAttribute("tabindex", "-1")
  section.focus({ preventScroll: true })
  try {
    window.history.replaceState(null, "", `#${id}`)
  } catch {
    // The address could not be written (a page in a frame, say): the page is there all the same.
  }
}

/** The links that lead down a page to its sections. */
export function SubNavAnchors({ anchors, className }: SubNavAnchorsProps): ReactElement {
  const [current, setCurrent] = useState<string | null>(null)
  return (
    <nav aria-label="页面内导航" className={cn("flex flex-wrap items-center gap-1", className)}>
      {anchors.map((anchor) => (
        <a
          key={anchor.id}
          href={`#${anchor.id}`}
          aria-current={current === anchor.id ? "location" : undefined}
          className="rounded-md px-2.5 py-1 text-sm text-muted-foreground transition-colors hover:bg-accent hover:text-accent-foreground aria-[current=location]:bg-link-soft aria-[current=location]:font-medium aria-[current=location]:text-link"
          onClick={(event) => {
            goTo(event, anchor.id)
            setCurrent(anchor.id)
          }}
        >
          {anchor.label}
        </a>
      ))}
    </nav>
  )
}
