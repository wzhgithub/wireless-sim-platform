/**
 * The way a page follows what it is waiting for: call back every few seconds
 * while there is something to watch (design summary 8.4 — the page asks the
 * gateway again at a fixed interval), stop when there is not, and clean the
 * timer up when the page goes away. The callback is always the latest one given,
 * so a refresh sees fresh state without re-arming the interval.
 */

import { useEffect, useRef } from "react"

/**
 * Calls `callback` every `intervalMs` milliseconds while `intervalMs` is not
 * null; passing null stops the calling and clears the timer.
 */
export function useIntervalRefresh(callback: () => void, intervalMs: number | null): void {
  const latest = useRef(callback)
  useEffect(() => {
    latest.current = callback
  }, [callback])
  useEffect(() => {
    if (intervalMs === null) {
      return
    }
    const handle = window.setInterval(() => latest.current(), intervalMs)
    return () => {
      window.clearInterval(handle)
    }
  }, [intervalMs])
}
