/**
 * The camera of a twin page's viewport as the page keeps it (features 8, 9 and 10): which view
 * was last asked for, and which node is followed. A page's keys and the viewport's own buttons
 * ask through the same controls, so that pressing 3 and pressing 跟随 do one thing.
 *
 * The follow view follows the node the page has selected, and keeps following the last one when
 * the selection is cleared. The focus view is asked for one node by its id.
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

/** The camera controls of a page, for the node the page has selected. */
export function useCameraControls(selectedNodeId: string | null): CameraControls {
  const [order, setOrder] = useState<CameraRequest>({ preset: "overview", serial: 1 })
  const [followedNodeId, setFollowedNodeId] = useState<string | null>(null)
  const lastFollowed = useRef<string | null>(null)

  const takePreset = useCallback(
    (preset: CameraPresetId): void => {
      if (preset === "follow") {
        const target = selectedNodeId ?? lastFollowed.current
        lastFollowed.current = target
        setFollowedNodeId(target)
      } else {
        setFollowedNodeId(null)
      }
      setOrder((previous) => ({ preset, serial: previous.serial + 1 }))
    },
    [selectedNodeId],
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
