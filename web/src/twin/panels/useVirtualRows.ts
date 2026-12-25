/**
 * The rows of a long list that are on screen, and the room left for the rest.
 *
 * A run may hold more than a thousand terminals. A list that drew a row for each of them would
 * put a thousand rows in the page and answer every keystroke of a search by redrawing them all.
 * So the list draws the rows its viewport shows, and a few more above and below, so that a
 * scroll never shows an empty edge; everything between them is kept as blank room as tall as
 * the rows it stands for. The list is as long as it would be — it scrolls the same — and the
 * page holds only a window of its rows.
 *
 * Where the viewport's height cannot be measured (a browser that draws nothing), a viewport's
 * worth of rows is assumed, so that the window has a size.
 */

import { useEffect, useState } from "react"
import type { RefObject, UIEvent } from "react"

/** The height a viewport is assumed to have where it cannot be measured, in pixels. */
const ASSUMED_VIEWPORT_PX = 360

/** How many rows beyond each edge of the viewport are drawn, so that an edge never shows blank. */
const OVERSCAN_ROWS = 5

export interface VirtualRows {
  /** The first row drawn, and the one after the last. */
  readonly first: number
  readonly end: number
  /** The room left above the first row drawn, and below the last, in pixels. */
  readonly roomAbove: number
  readonly roomBelow: number
}

/** The rows of a list of `count` rows that a viewport shows, given how far down it is scrolled and how tall it is. */
export function visibleRows(count: number, rowHeightPx: number, scrollTopPx: number, viewportHeightPx: number): VirtualRows {
  const height = viewportHeightPx > 0 ? viewportHeightPx : ASSUMED_VIEWPORT_PX
  const firstVisible = Math.floor(Math.max(0, scrollTopPx) / rowHeightPx)
  const rowsInView = Math.ceil(height / rowHeightPx)
  const first = Math.max(0, firstVisible - OVERSCAN_ROWS)
  const end = Math.min(count, firstVisible + rowsInView + OVERSCAN_ROWS)
  return { first, end, roomAbove: first * rowHeightPx, roomBelow: Math.max(0, count - end) * rowHeightPx }
}

export interface VirtualList {
  readonly rows: VirtualRows
  /** Set on the list's `onScroll`: notes how far down it is, and how tall it is. */
  readonly onScroll: (event: UIEvent<HTMLElement>) => void
}

/** The window of rows a list shows, kept as the list is scrolled and as its room changes. */
export function useVirtualRows(count: number, rowHeightPx: number, viewport: RefObject<HTMLElement | null>): VirtualList {
  const [scrollTop, setScrollTop] = useState(0)
  const [height, setHeight] = useState(0)

  useEffect(() => {
    const element = viewport.current
    if (element === null) {
      return
    }
    const measure = (): void => setHeight(element.clientHeight)
    measure()
    if (typeof ResizeObserver === "function") {
      const observer = new ResizeObserver(measure)
      observer.observe(element)
      return () => observer.disconnect()
    }
    return () => undefined
  }, [viewport])

  return {
    rows: visibleRows(count, rowHeightPx, scrollTop, height),
    onScroll: (event) => {
      setScrollTop(event.currentTarget.scrollTop)
      setHeight(event.currentTarget.clientHeight)
    },
  }
}
