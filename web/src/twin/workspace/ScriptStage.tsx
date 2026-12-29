/**
 * The stage of the opening view of a place: the scene of the run's window on screen, and — until the
 * engine has made a run of the scene, or while another is being made — the scene as the preview of
 * its script, moving as time passes.
 *
 * The preview is geometry alone (`../shared/scriptPreviewMotion` and `./scriptPreview`): each node
 * the script binds to a route of the place is carried along it, and nothing of the radio is worked
 * out. The moment of the preview is told by the browser's animation frames (`./useScriptPreview`).
 *
 * The stage is one mounted thing for as long as the place is on screen, whichever of the two is
 * shown: when the run's first window arrives it takes the place of the preview inside the same
 * viewport, and nothing of the scene is drawn afresh or mounted again.
 */

import { useMemo } from "react"
import type { ReactElement } from "react"
import type { TwinScene } from "../shared/twinScene"
import { sceneAtTime } from "./scriptPreview"
import type { PreviewPlan } from "./scriptPreview"
import { useScriptPreview } from "./useScriptPreview"
import { WorkspaceStage } from "./WorkspaceStage"
import type { WorkspaceStageProps } from "./WorkspaceStage"

/** A preview in which nothing moves. */
const NOTHING_MOVES: PreviewPlan = { routes: [], movers: [] }

export interface ScriptStageProps extends Omit<WorkspaceStageProps, "scene"> {
  /** The scene as its script sets it out, before any run of it. */
  readonly scripted: TwinScene
  /** What moves in the script, and along which routes of the place; null where the scene is not read yet. */
  readonly plan: PreviewPlan | null
  /** How long the script is, in seconds; the preview begins again there. */
  readonly durationS: number
  /** The scene of the run's window on screen; null while the scene is the preview of its script. */
  readonly window: TwinScene | null
}

/** The stage of the opening view: the run's window where one is on screen, and the script's preview otherwise. */
export function ScriptStage({ scripted, plan, durationS, window: onScreen, ...stage }: ScriptStageProps): ReactElement {
  const intoScriptS = useScriptPreview(onScreen === null, durationS)
  const scene = useMemo(() => onScreen ?? sceneAtTime(scripted, plan ?? NOTHING_MOVES, intoScriptS), [onScreen, scripted, plan, intoScriptS])
  return <WorkspaceStage scene={scene} {...stage} />
}
