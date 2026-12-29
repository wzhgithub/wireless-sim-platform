/**
 * The default run of a scene: the run the workspace asks for by itself when it opens on a scene
 * that has no run to show (the record's Q2, as it was settled).
 *
 * A person opening a place sees it move at once — the preview of its script, drawn as geometry
 * alone — while the engine computes one run of the scene, and the workspace then goes over to
 * playing that run. The run is asked for as the workbench asks for one: a twin session is opened on
 * the scene, on the reference engine, and the run that computes the scene exactly is queued and read
 * until the job that makes it ends. Nothing of the request is the preview's, and nothing of the
 * preview reaches the run.
 *
 * The ask is the gateway's to refuse — the boundary of a Live Site, an engine that is not to be
 * had, a session that has ended — and a refusal is never thrown at the page: the workspace stays on
 * the preview of the script and says what became of the run in a sentence of its own.
 *
 * A scene is asked for once by one gateway session, however often the page that shows it is
 * mounted: a page drawn again in strict mode, or one a person comes back to, finds the run that was
 * asked for instead of asking for another. A run that was refused is not kept: the page that comes
 * back to the scene may ask again, as the engine may be back.
 */

import { useEffect, useRef, useState } from "react"
import { GatewayError } from "../../api/gatewayClient"
import type { GatewayClient } from "../../api/gatewayClient"
import { errorMessageOf } from "../../results/RequestStates"
import type { EngineBackendKind, TwinSceneBundleJson } from "../api/types"
import { fetchJob, isSiteLockedRefusal, openSession, runSession } from "../workbench/workbenchApi"
import type { TwinJobJson } from "../workbench/workbenchApi"

/** A scene to run by default, with the name that makes its run the run of no other scene. */
export interface SceneToRun {
  readonly bundle: TwinSceneBundleJson
  /**
   * What tells this scene, as it is to be run, from every other — the digest of the scene as it
   * stands. A scene run under another scheduler is another scene by this name.
   */
  readonly key: string
}

/** How the default run stands, for the page that asked for it. */
export type DefaultRun =
  /** Nothing is to be shown: there is no scene to run, or the address says nothing is to play. */
  | { readonly state: "idle"; readonly reason: "no-scene" | "not-asked" }
  /** The run has been asked for and is being computed. */
  | { readonly state: "asking" }
  /** The run is made, and is the one named. */
  | { readonly state: "ready"; readonly runId: string }
  /** The gateway would not make the run, or the job that was to make it ended without one. */
  | { readonly state: "refused"; readonly message: string }

/** The least and the most time between two readings of how the job stands. */
const LEAST_POLL_MS = 250
const MOST_POLL_MS = 2000

/** The engine a default run is asked on and the windows it is read in: the workbench's own defaults. */
const DEFAULT_ENGINE: EngineBackendKind = "python_ref"
const DEFAULT_WINDOW_MS = 100

/** The run asked of each scene by one gateway session, by the scene's name. */
const askedOf = new WeakMap<GatewayClient, Map<string, Promise<string>>>()

/** A run that could not be made, and the sentence that says why. */
class DefaultRunRefused extends Error {}

/** The run a job that ended made, by what it says of it. */
function runOf(job: TwinJobJson): string | null {
  const runId = job.result["run_id"]
  if (typeof runId === "string" && runId !== "") {
    return runId
  }
  return job.target_ref_id === "" ? null : job.target_ref_id
}

/** Reads the job of a run until it ends, a little further apart each time; answers the run it made. */
async function awaitJob(client: GatewayClient, jobId: string, pollMs: number): Promise<string> {
  let delay = pollMs
  for (;;) {
    const job = await fetchJob(client, jobId)
    if (job.status === "succeeded") {
      const runId = runOf(job)
      if (runId === null) {
        throw new DefaultRunRefused("这次计算结束了，但没有产生运行。")
      }
      return runId
    }
    if (job.status === "failed" || job.status === "cancelled") {
      throw new DefaultRunRefused(`这次计算没有完成（${job.error_code ?? job.status}）。`)
    }
    await new Promise<void>((resolve) => {
      window.setTimeout(resolve, delay)
    })
    delay = Math.min(MOST_POLL_MS, delay * 2)
  }
}

/** Asks the gateway for one run of a scene, and answers the id of the run once it is made. */
async function askForRun(client: GatewayClient, bundle: TwinSceneBundleJson, pollMs: number): Promise<string> {
  const session = await openSession(client, { bundle, engine_backend: DEFAULT_ENGINE, window_ms: DEFAULT_WINDOW_MS })
  const job = await runSession(client, session.session_id)
  return awaitJob(client, job.job_id, pollMs)
}

/**
 * The promise of a scene's default run: the one already made or being made where the gateway
 * session has asked for it, and a new ask otherwise. A refusal is forgotten as soon as it is known,
 * so that the page which comes back to the scene is not held to it.
 */
function defaultRunOf(client: GatewayClient, scene: SceneToRun, pollMs: number): Promise<string> {
  let asked = askedOf.get(client)
  if (asked === undefined) {
    asked = new Map()
    askedOf.set(client, asked)
  }
  const runs = asked
  const known = runs.get(scene.key)
  if (known !== undefined) {
    return known
  }
  const run = askForRun(client, scene.bundle, pollMs).catch((error: unknown) => {
    runs.delete(scene.key)
    throw error
  })
  // The refusal is told of by whoever waits on the run; where nobody does, it is not left for the runtime to report.
  run.catch(() => undefined)
  runs.set(scene.key, run)
  return run
}

/** What became of a run the gateway would not make, in a sentence of the console's own. */
function refusalWords(error: unknown): string {
  if (error instanceof DefaultRunRefused) {
    return error.message
  }
  if (isSiteLockedRefusal(error)) {
    return "这个场景要改动现场（Live Site）的设备，而现场设备只读，网关已拒绝。"
  }
  if (error instanceof GatewayError && error.status === 503) {
    return error.code === "ENGINE_UNAVAILABLE" ? "引擎当前不可用，请稍后再打开这个场所。" : "网关暂时无法完成这项请求，请稍后再打开这个场所。"
  }
  if (error instanceof GatewayError && error.status === 404) {
    return "网关中没有这个场景或它所在的场所。"
  }
  return errorMessageOf(error)
}

/** What the page shows of a run that was refused: its sentence, said as the preview's own. */
const NO_SCENE: DefaultRun = { state: "idle", reason: "no-scene" }
const NOT_ASKED: DefaultRun = { state: "idle", reason: "not-asked" }

/**
 * The default run of a scene, asked for by the page that shows the scene.
 *
 * Nothing is asked where `scene` is null or where `autoplay` is false — the address says that
 * nothing is to play (`?autoplay=0`), and the scene stays a preview of its script. `pollMs` is the
 * least time between two readings of how the job stands; short where a test has no time to wait.
 */
export function useDefaultRun(
  client: GatewayClient,
  scene: SceneToRun | null,
  options: { readonly autoplay: boolean; readonly pollMs?: number },
): DefaultRun {
  const { autoplay } = options
  const pollMs = options.pollMs ?? LEAST_POLL_MS
  const key = scene?.key ?? null
  const [run, setRun] = useState<DefaultRun>(NO_SCENE)
  // The scene is asked for by its name, and what the name stands for is read when it is asked for:
  // a page drawn again with the same scene in another wrapper asks for nothing more.
  const bundleOf = useRef(scene?.bundle)
  bundleOf.current = scene?.bundle

  useEffect(() => {
    const bundle = bundleOf.current
    if (key === null || bundle === undefined) {
      setRun(NO_SCENE)
      return
    }
    if (!autoplay) {
      setRun(NOT_ASKED)
      return
    }
    let current = true
    // A page drawn again while the run is asked for is not told of it a second time: told anew, it
    // would draw itself again, and be told again.
    setRun((shown) => (shown.state === "asking" ? shown : { state: "asking" }))
    defaultRunOf(client, { bundle, key }, pollMs).then(
      (runId) => {
        if (current) {
          setRun({ state: "ready", runId })
        }
      },
      (error: unknown) => {
        if (current) {
          setRun({ state: "refused", message: `没有自动计算这个场景：${refusalWords(error)}` })
        }
      },
    )
    return () => {
      // A page that has left the scene, or moved to another, is told nothing more of this run.
      current = false
    }
  }, [client, key, autoplay, pollMs])

  return run
}
