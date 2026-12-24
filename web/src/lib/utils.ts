import { clsx } from "clsx"
import type { ClassValue } from "clsx"
import { twMerge } from "tailwind-merge"

/**
 * The classes of a part: those the part gives itself, and those a page adds. Where the two say
 * different things of one property (a width, a colour), the page's word is the one that holds.
 */
export function cn(...classes: ClassValue[]): string {
  return twMerge(clsx(classes))
}
