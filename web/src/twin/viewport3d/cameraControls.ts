/**
 * The camera of a twin page's viewport as the page keeps it (features 8, 9 and 10): which view
 * was last asked for, and which node is followed. A page's keys and the viewport's own buttons
 * ask through the same controls, so that pressing 3 and pressing 跟随 do one thing.
 *
 * The follow view follows the node the page has selected, and keeps following the last one when
 * the selection is cleared. Where neither names a node, it follows the scene's own terminal — the
 * one a page chooses for it, as {@link pickDefaultFollowNodeId} does — so that pressing 跟随 on a
 * place with a walker in it follows the walker, and does not stand still looking at nothing. The
 * focus view is asked for one node by its id.
 */

import { useCallback, useRef, useState } from "react"
import type { CameraPresetId, CameraRequest } from "../shared/cameraPresets"

export interface CameraControls {
  /** The view asked for last. Its serial rises with each request, so the same view can be asked for again. */
  readonly order: CameraRequest
  /** The node the viewport follows, or null when it follows none. */
  readonly followedNodeId: string | null
  /** Asks for one of the four named views; the follow view follows the selected node. */
  takePreset(preset: CameraPresetId): void
  /** Asks for a close view of one node. */
  locate(nodeId: string): void
  /** Asks for the whole place, following none. */
  reset(): void
}

/**
 * The camera controls of a page, for the node the page has selected.
 *
 * @param selectedNodeId The node the person chose, which the follow view follows first.
 * @param defaultFollowNodeId The node the follow view falls back on where no node was chosen and none was followed before —
 *   a scene's own terminal to follow, or null where the scene has none.
 */
export function useCameraControls(selectedNodeId: string | null, defaultFollowNodeId: string | null = null): CameraControls {
  const [order, setOrder] = useState<CameraRequest>({ preset: "overview", serial: 1 })
  const [followedNodeId, setFollowedNodeId] = useState<string | null>(null)
  const lastFollowed = useRef<string | null>(null)

  const takePreset = useCallback(
    (preset: CameraPresetId): void => {
      if (preset === "follow") {
        const target = selectedNodeId ?? lastFollowed.current ?? defaultFollowNodeId
        lastFollowed.current = target
        setFollowedNodeId(target)
      } else {
        setFollowedNodeId(null)
      }
      setOrder((previous) => ({ preset, serial: previous.serial + 1 }))
    },
    [selectedNodeId, defaultFollowNodeId],
  )

  const locate = useCallback((nodeId: string): void => {
    setFollowedNodeId(null)
    setOrder((previous) => ({ preset: "focus", serial: previous.serial + 1, nodeId }))
  }, [])

  const reset = useCallback((): void => {
    setFollowedNodeId(null)
    setOrder((previous) => ({ preset: "overview", serial: previous.serial + 1 }))
  }, [])

  return { order, followedNodeId, takePreset, locate, reset }
}
