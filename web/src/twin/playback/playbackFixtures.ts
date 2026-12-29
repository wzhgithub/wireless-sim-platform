/**
 * Fixtures for the playback parts: a run's answers held in memory, for a store to read as it
 * would read the gateway. The frames are those of `../api/twinFixtures.ts`.
 */

import { playbackFramesPageFixture, playbackMetaFixture } from "../api/twinFixtures"
import type { PlaybackDetailResponseJson } from "../api/types"
import type { FrameStoreSources } from "./frameStore"

export const SMALL_RUN = { stationCount: 2, terminalCount: 4 } as const

/** A run's three answers, from memory: nothing is asked of any gateway. */
export function memoryPlayback(shape: { readonly stationCount?: number; readonly terminalCount?: number; readonly durationS?: number } = {}): FrameStoreSources {
  return {
    meta: async () => playbackMetaFixture(shape),
    page: async (fromIdx, limit) => playbackFramesPageFixture(fromIdx, limit, shape),
    detail: async (windowIdx, nodeId): Promise<PlaybackDetailResponseJson> => ({
      run_id: "run-1",
      window_idx: windowIdx,
      node_id: nodeId,
      prb_allocations: [],
      packets: [],
    }),
  }
}

/** Lets what has been asked for arrive. */
export async function settles(times = 8): Promise<void> {
  for (let tick = 0; tick < times; tick += 1) {
    await Promise.resolve()
  }
}

/**
 * Says what the simulated browser answers when a page asks whether the person prefers less
 * motion: that they do, that they do not, or — asked nothing — that it cannot be asked at all.
 * A test that changes it puts it back (`motionPreferred(false)`), as the test browser has it.
 */
export function motionPreferred(preferred: boolean | "unaskable"): void {
  Object.defineProperty(window, "matchMedia", {
    configurable: true,
    writable: true,
    value:
      preferred === "unaskable"
        ? undefined
        : (query: string): MediaQueryList => ({
            matches: preferred && query === "(prefers-reduced-motion: reduce)",
            media: query,
            onchange: null,
            addListener: () => undefined,
            removeListener: () => undefined,
            addEventListener: () => undefined,
            removeEventListener: () => undefined,
            dispatchEvent: () => false,
          }),
  })
}
