import { clsx } from "clsx"
import type { ClassValue } from "clsx"
import { extendTailwindMerge } from "tailwind-merge"

/**
 * The classes of a part: those the part gives itself, and those a page adds. Where the two say
 * different things of one property (a width, a colour), the page's word is the one that holds.
 *
 * The joining knows the design system's own steps by name — the sizes of its type scale
 * (`text-control`, `text-h1`, …), its weights, its corners and its shadows — as it knows the
 * stylesheet tool's own: a step it did not know would be taken for a colour, and a part's colour
 * would be dropped for it.
 */
const twMerge = extendTailwindMerge({
  extend: {
    classGroups: {
      "font-size": [{ text: ["control", "h1", "h2", "h3", "figure", "figure-lg"] }],
      "font-weight": [{ font: ["heading"] }],
      rounded: [{ rounded: ["chip", "tag", "control", "tile", "mark", "panel", "dialog"] }],
      shadow: [{ shadow: ["card", "tile", "float", "mark", "dialog"] }],
    },
  },
})

export function cn(...classes: ClassValue[]): string {
  return twMerge(clsx(classes))
}
