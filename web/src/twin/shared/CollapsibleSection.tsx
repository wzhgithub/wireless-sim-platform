/**
 * A named region of a twin page that folds (feature 75): a panel whose content stays in place,
 * hidden, while it is folded. Whether it is folded is the HTML's own `hidden` attribute, as it is
 * for every panel of the console, so that what is folded for a person is folded for every test.
 *
 * The section carries the `id` a sub-navigation anchor names, with room left above it for the
 * page's heading when the page is taken there.
 */

import { ChevronDown } from "lucide-react"
import { useState } from "react"
import type { ReactElement, ReactNode } from "react"
import { cn } from "../../lib/utils"
import { Button, Panel } from "../../ui/kit"

export interface CollapsibleSectionProps {
  /** The id of the section, which an anchor of the page's sub-navigation names. */
  readonly id: string
  /** The section's name: its heading, and the name of the region it is. */
  readonly label: string
  /** A sentence under the name, on what the section holds. */
  readonly description?: string
  /** The level of its heading: the second inside a page, the third inside another section. */
  readonly level?: 2 | 3
  /** Whether the section is open when the page draws it; open unless the page says otherwise. */
  readonly defaultOpen?: boolean
  /** What the section offers to do beside its fold, set at the end of its heading's line. */
  readonly extra?: ReactNode
  readonly className?: string
  readonly children: ReactNode
}

/** A named region that folds, keeping what it holds where it was. */
export function CollapsibleSection({
  id,
  label,
  description,
  level = 2,
  defaultOpen = true,
  extra,
  className,
  children,
}: CollapsibleSectionProps): ReactElement {
  const [open, setOpen] = useState(defaultOpen)
  const contentId = `${id}-content`
  return (
    <div id={id} className={cn("scroll-mt-24", className)}>
      <Panel
        label={label}
        level={level}
        description={description}
        extra={
          <>
            {extra}
            <Button
              variant="ghost"
              size="icon-sm"
              aria-label={`${open ? "折叠" : "展开"}「${label}」`}
              aria-expanded={open}
              aria-controls={contentId}
              onClick={() => setOpen((wasOpen) => !wasOpen)}
            >
              <ChevronDown aria-hidden="true" className={cn("transition-transform", open && "rotate-180")} />
            </Button>
          </>
        }
      >
        <div id={contentId} hidden={!open}>
          {children}
        </div>
      </Panel>
    </div>
  )
}
