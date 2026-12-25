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
