/**
 * The default run of a scene: the run the workspace asks for by itself when it opens on a scene
 * that has no run to show (the record's Q2, as it was settled).
 *
 * A person opening a place sees it move at once — the preview of its script, drawn as geometry
 * alone — while the engine computes one run of the scene, and the workspace then goes over to
 * playing that run. The run is asked for as the workbench asks for one: a twin session is opened on
 * the scene, on the reference engine, and the run that computes the scene exactly is queued and its
 * job read until the job ends. Nothing of the request is the preview's, and nothing of the preview
 * reaches the run.
 *
 * The ask is the gateway's to refuse — the boundary of a Live Site, an engine that is not to be
 * had, a session that has ended — and a refusal is never thrown at the page: the workspace stays on
 * the preview of the script and says what became of the run in a sentence of its own.
 *
 * Submitting the run and reading its job are kept apart, because a page may come and go while the
 * engine works:
 *
 * - A run is submitted once for a scene by one gateway session, however often the page that shows
 *   the scene is mounted. The submission — the session opened and the run queued — is the gateway
 *   session's to keep, and outlives any page.
 * - The reading of the job is each page's own. It ends the moment the page lets the scene go — by
 *   unmounting, or by opening another scene: no pause and no request outlive the page. A page that
 *   comes back to the scene while the job still runs reads the same job, and submits nothing.
 * - A page waits on a job for two minutes at most. A job that has not ended by then is given up,
 *   and the page says so and stays on the preview; the page that comes back may wait on it again.
 * - The run a job made is kept for the scene, so that a page which comes back finds it without
 *   asking. A run the gateway would not submit, and a job that ended without a run, are not kept:
 *   the page which comes back to the scene may ask again, as the engine may be back.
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
  /** The gateway would not make the run, the job that was to make it ended without one, or it did not end in time. */
  | { readonly state: "refused"; readonly message: string }

/** The least and the most time between two readings of how the job stands. */
const LEAST_POLL_MS = 250
const MOST_POLL_MS = 2000

/** The longest a page waits on the job that makes a scene's run, counted over the pauses between its readings of the job. */
export const MOST_WAIT_MS = 120_000

/** The engine a default run is asked on and the windows it is read in: the workbench's own defaults. */
const DEFAULT_ENGINE: EngineBackendKind = "python_ref"
const DEFAULT_WINDOW_MS = 100

/** A scene's default run as one gateway session holds it: the job its run was queued as, and the run once a page has read that the job made it. */
interface SceneRun {
  /** The id of the job the run was queued as; rejected where the gateway would not open the session or queue the run. */
  readonly job: Promise<string>
  /** The run the job made, once a page has read it; null until then. */
  runId: string | null
}

/** What each gateway session holds of the scenes' default runs, by each scene's name. */
const submitted = new WeakMap<GatewayClient, Map<string, SceneRun>>()

/** A run that could not be had, and the sentence that says why. */
class DefaultRunRefused extends Error {
  constructor(
    message: string,
    /** Whether the job that was to make the run has ended, so that waiting on it again can come to nothing. */
    readonly jobEnded: boolean = true,
  ) {
    super(message)
    this.name = "DefaultRunRefused"
  }
}

/** The scenes' default runs one gateway session holds. */
function scenesOf(client: GatewayClient): Map<string, SceneRun> {
  let scenes = submitted.get(client)
  if (scenes === undefined) {
    scenes = new Map()
    submitted.set(client, scenes)
  }
  return scenes
}

/** Submits the run of a scene — opens a session on it and queues the run — and answers the id of the job that makes the run. */
async function submitRun(client: GatewayClient, bundle: TwinSceneBundleJson): Promise<string> {
  const session = await openSession(client, { bundle, engine_backend: DEFAULT_ENGINE, window_ms: DEFAULT_WINDOW_MS })
  const job = await runSession(client, session.session_id)
  return job.job_id
}

/**
 * The scene's default run as the gateway session holds it: the one already submitted, or a new
 * submission where none was. Nothing is kept of a submission the gateway refuses, so that the page
 * which comes back to the scene may ask again; and the refusal is not left for the runtime to
 * report where no page waits on it.
 */
function runOfScene(client: GatewayClient, scene: SceneToRun): SceneRun {
  const scenes = scenesOf(client)
  const known = scenes.get(scene.key)
  if (known !== undefined) {
    return known
  }
  const run: SceneRun = { job: submitRun(client, scene.bundle), runId: null }
  void run.job.catch(() => {
    forget(client, scene.key, run)
  })
  scenes.set(scene.key, run)
  return run
}

/** Keeps a scene's run no longer, where the run held for it is still this one. */
function forget(client: GatewayClient, key: string, run: SceneRun): void {
  const scenes = submitted.get(client)
  if (scenes !== undefined && scenes.get(key) === run) {
    scenes.delete(key)
  }
}

/** The run a job that ended made, by what it says of it. */
function runIdOf(job: TwinJobJson): string | null {
  const runId = job.result["run_id"]
  if (typeof runId === "string" && runId !== "") {
    return runId
  }
  return job.target_ref_id === "" ? null : job.target_ref_id
}

/** How a page takes part in the reading of a job: it says when it has let the reading go, and is told of each pause so that it can end it. */
interface Reading {
  /** Whether the page that waits on the job has let the reading go. */
  readonly letGo: () => boolean
  /** Told of each pause between two readings, as it begins, so that the page can end it when it lets the reading go. */
  readonly pausing: (pause: number) => void
}

/**
 * Reads the job of a run until it ends, a little further apart each time, and answers the run it
 * made. Null where the page let the reading go before the job ended: nothing is read and no pause
 * is kept after that. A job that has not ended within `maxWaitMs` of pauses is given up.
 */
async function readJob(client: GatewayClient, jobId: string, pollMs: number, maxWaitMs: number, reading: Reading): Promise<string | null> {
  let delay = pollMs
  let pausedMs = 0
  for (;;) {
    // A reading that was asked for is finished whatever the page has done meanwhile: its answer is
    // the run's, and is kept for a page that comes back to the scene.
    const job = await fetchJob(client, jobId)
    if (job.status === "succeeded") {
      const runId = runIdOf(job)
      if (runId === null) {
        throw new DefaultRunRefused("这次计算结束了，但没有产生运行。")
      }
      return runId
    }
    if (job.status === "failed" || job.status === "cancelled") {
      throw new DefaultRunRefused(`这次计算没有完成（${job.error_code ?? job.status}）。`)
    }
    if (reading.letGo()) {
      return null
    }
    if (pausedMs + delay > maxWaitMs) {
      throw new DefaultRunRefused(`引擎在 ${String(Math.round(maxWaitMs / 1000))} 秒内没有算完这次运行，这里不再等待；可以打开场景自行计算。`, false)
    }
    await new Promise<void>((resolve) => {
      reading.pausing(window.setTimeout(resolve, delay))
    })
    if (reading.letGo()) {
      return null
    }
    pausedMs += delay
    delay = Math.min(MOST_POLL_MS, delay * 2)
  }
}

/** What became of a run that could not be had, in a sentence of the console's own. */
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

/** What the page shows where there is no run to wait for. */
const NO_SCENE: DefaultRun = { state: "idle", reason: "no-scene" }
const NOT_ASKED: DefaultRun = { state: "idle", reason: "not-asked" }

/**
 * The default run of a scene, asked for by the page that shows the scene.
 *
 * Nothing is asked where `scene` is null or where `autoplay` is false — the address says that
 * nothing is to play (`?autoplay=0`), and the scene stays a preview of its script. `pollMs` is the
 * least time between two readings of how the job stands, and `maxWaitMs` the longest the page waits
 * on the job; both are short where a test has no time to wait. The reading of the job ends with the
 * page: when the page lets the scene go, nothing more is read of the job.
 */
export function useDefaultRun(
  client: GatewayClient,
  scene: SceneToRun | null,
  options: { readonly autoplay: boolean; readonly pollMs?: number; readonly maxWaitMs?: number },
): DefaultRun {
  const { autoplay } = options
  const pollMs = options.pollMs ?? LEAST_POLL_MS
  const maxWaitMs = options.maxWaitMs ?? MOST_WAIT_MS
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
    // The reading of the job is this page's own, and ends when the page lets the scene go: from then
    // on it pauses no more and asks nothing more. A reading already asked for is let to finish, and
    // its answer is kept with the scene's run for a page that comes back.
    let letGo = false
    let pause: number | undefined
    const reading: Reading = {
      letGo: () => letGo,
      pausing: (handle) => {
        pause = handle
      },
    }
    /** Tells the page how the run stands, unless the page has let the scene go. */
    const tell = (next: DefaultRun): void => {
      if (!letGo) {
        setRun(next)
      }
    }
    // A page drawn again while the run is asked for is not told of it a second time: told anew, it
    // would draw itself again, and be told again.
    setRun((shown) => (shown.state === "asking" ? shown : { state: "asking" }))
    const submittedRun = runOfScene(client, { bundle, key })
    void (async (): Promise<void> => {
      const jobId = await submittedRun.job
      if (submittedRun.runId !== null) {
        tell({ state: "ready", runId: submittedRun.runId })
        return
      }
      if (letGo) {
        return
      }
      const runId = await readJob(client, jobId, pollMs, maxWaitMs, reading)
      if (runId === null) {
        return
      }
      submittedRun.runId = runId
      tell({ state: "ready", runId })
    })().catch((error: unknown) => {
      // A job that ended without a run is not held against the scene: a page that comes back may
      // submit the run again. A wait that ran out is, since the job may still end.
      if (error instanceof DefaultRunRefused && error.jobEnded) {
        forget(client, key, submittedRun)
      }
      tell({ state: "refused", message: `没有自动计算这个场景：${refusalWords(error)}` })
    })
    return () => {
      letGo = true
      if (pause !== undefined) {
        window.clearTimeout(pause)
      }
    }
  }, [client, key, autoplay, pollMs, maxWaitMs])

  return run
}
