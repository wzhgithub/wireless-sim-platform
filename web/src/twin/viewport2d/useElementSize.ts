/**
 * How much room an element has on the page, kept as the page changes it.
 */

import { useEffect, useState } from "react"
import type { RefObject } from "react"

export interface ElementSize {
  readonly width: number
  readonly height: number
  /** Whether the page itself said so; false while the room is only assumed. */
  readonly measured: boolean
}

type Room = Pick<ElementSize, "width" | "height">

/** The room assumed until the page can be measured, and where it cannot be (a browser that draws nothing). */
const ASSUMED: ElementSize = { width: 640, height: 360, measured: false }

/** What a measurement of the page's own says, when it says anything. */
function measured(width: number, height: number): Room | null {
  return width > 0 && height > 0 ? { width, height } : null
}

/**
 * The size of an element, read when it is drawn and whenever the page gives it more or less
 * room. Where nothing can be measured, a viewport's worth of room is assumed, so that a view
 * still has a size to fit into.
 */
export function useElementSize(ref: RefObject<HTMLElement | SVGElement | null>): ElementSize {
  const [size, setSize] = useState<ElementSize>(ASSUMED)

  useEffect(() => {
    const element = ref.current
    if (element === null) {
      return
    }
    const read = (): void => {
      const next = measured(element.clientWidth, element.clientHeight) ?? measured(element.getBoundingClientRect().width, element.getBoundingClientRect().height)
      if (next !== null) {
        setSize({ ...next, measured: true })
      }
    }
    read()
    if (typeof ResizeObserver === "function") {
      const observer = new ResizeObserver(read)
      observer.observe(element)
      window.addEventListener("resize", read)
      return () => {
        observer.disconnect()
        window.removeEventListener("resize", read)
      }
    }
    window.addEventListener("resize", read)
    return () => window.removeEventListener("resize", read)
  }, [ref])

  return size
}
