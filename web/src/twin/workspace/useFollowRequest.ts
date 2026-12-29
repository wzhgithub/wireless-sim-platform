/**
 * The way a page asks its camera to follow a terminal it has just chosen.
 *
 * The camera's follow view follows the terminal the page has chosen (`useCameraControls`): it reads
 * the page's choice when the view is taken. A page that chooses a terminal and asks for the follow
 * view in the same breath asks too early — the camera still holds the choice before — and follows
 * the terminal that was chosen before, or none. So the ask is kept until the page's choice is the
 * terminal asked for, and the view is taken then.
 */

import { useCallback, useEffect, useRef, useState } from "react"
import type { CameraControls } from "../viewport3d/cameraControls"

/**
 * Asks for the camera's follow view, taken once `nodeId` is the page's chosen node.
 *
 * @param camera The page's camera.
 * @param selectedNodeId The node the page has chosen, as it stands.
 * @returns The way to ask: called with a terminal as the page chooses it.
 */
export function useFollowRequest(camera: CameraControls, selectedNodeId: string | null): (nodeId: string) => void {
  const [asked, setAsked] = useState<string | null>(null)
  // The way a view is taken follows the page's choice of a node: the latest way is kept, not the first.
  const takeView = useRef(camera.takePreset)
  takeView.current = camera.takePreset
  useEffect(() => {
    if (asked !== null && selectedNodeId === asked) {
      takeView.current("follow")
      setAsked(null)
    }
  }, [asked, selectedNodeId])
  return useCallback((nodeId: string) => setAsked(nodeId), [])
}
