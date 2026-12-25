/**
 * The live edits of one twin session, as the gateway takes them (features 36–39): an edit is
 * estimated the moment it is made and its exact recomputation is queued at the same time, and when
 * that has succeeded the exact run takes the place of the estimate with nothing left for a person
 * to do.
 *
 * Three rules run through it.
 *
 * **Nothing waits for a person.** A change is sent as it is made. No dialog stands between the
 * change and the request.
 *
 * **The newest edit the gateway has taken is the one that counts.** A later edit supersedes an
 * earlier one: once the gateway has taken it, it cancels the earlier recomputation, and an answer
 * that arrives for an earlier edit — its estimate or the state of its job — is let pass, since it
 * no longer describes the scene. The requests themselves are sent one after another, so that the
 * gateway writes the edits into its scene in the order they were made.
 *
 * **A refused edit changed nothing.** When the gateway refuses an edit — because it would change
 * what belongs to a Live Site, or names something the scene has not — the caller is told, and
 * takes the edit out of what it holds as the scene. The scene the workbench shows is then again
 * the scene the gateway holds. The gateway checks an edit before it cancels anything, so an edit
 * it refuses leaves the edit before it running: that edit's estimate stays on screen and its
 * recomputation is still followed to its exact run.
 *
 * A change no live edit can carry is made by opening a session on the scene as it then stands
 * (`rebuild`); an estimate is still shown at once, asked of the new session with an edit that
 * changes nothing. The run a session starts from, and the one shown after an explicit request,
 * are computed by `open` and `runNow`.
 */

import { useEffect, useRef, useState } from "react"
import { GatewayError, GatewayUnreachableError } from "../../api/gatewayClient"
import type { GatewayClient } from "../../api/gatewayClient"
import type {
  LiveEditPatchJson,
  TwinRecomputeResponseJson,
  TwinSceneBundleJson,
  TwinSessionResponseJson,
  TwinVenueJson,
} from "../api/types"
import type { EstimateJson, TwinJobJson, TwinLiveEditEstimateJson, TwinRestoreSiteResponseJson } from "./workbenchApi"
import {
  estimateEdit,
  fetchJob,
  fetchSession,
  fetchVenueDocument,
  isSupersededEditRefusal,
  openSession,
  recomputeEdit,
  recomputeStatus,
  restoreSite,
  runSession,
  saveVenue,
  workbenchErrorMessage,
} from "./workbenchApi"
import type { EditGroup } from "./liveEditModel"

/** How an edit stands whose exact result has not replaced its estimate. */
export type PendingPhase = "estimating" | "queued" | "running" | "failed" | "cancelled"

/** The newest edit whose exact result has not yet replaced its estimate. */
export interface PendingEdit {
  /** The gateway's number of the edit, counted from one in a session; 0 for a scene opened anew. */
  readonly seq: number
  readonly label: string
  readonly phase: PendingPhase
  /** The estimate of the edit; null until the gateway has answered, and then the one before it is still shown. */
  readonly estimate: EstimateJson | null
  readonly message: string
}

/**
 * A scene on its way to replacing the one on screen: its session has been opened and its exact
 * result is being computed. Its estimate is shown at once, apart from the edits of the session on
 * screen, which go on being followed until the new session takes over.
 */
export interface SceneEstimate {
  readonly label: string
  readonly estimate: EstimateJson | null
}

/** One exact run the workbench has shown, and what brought it about. */
export interface SessionRun {
  readonly runId: string
  readonly label: string
  /** A scene opened anew, or an edit — a live edit, a scene-level change or an explicit run. */
  readonly kind: "scene" | "edit"
}

/** What became of an edit that was sent. */
export type EditOutcome = { readonly ok: true } | { readonly ok: false; readonly error: unknown }

/** What the session tells the page as it goes. */
export type LiveEditEvent =
  /** The engine's exact result has taken the place of an estimate. */
  | { readonly type: "replaced"; readonly runId: string; readonly label: string }
  /** An exact run was computed that no estimate stood for: a scene opened, or an explicit request. */
  | { readonly type: "computed"; readonly runId: string; readonly label: string }
  /** The exact recomputation of an edit ended without a run. */
  | { readonly type: "failed"; readonly message: string }
  /** The exact recomputation of an edit was cancelled. */
  | { readonly type: "cancelled"; readonly label: string }

export interface LiveEditOptions {
  /** The engine the session runs on; the platform's default engine. */
  readonly engineBackend?: "python_ref" | "ns3_5g_lena"
  /** The length of the statistics windows the session's runs are aggregated into, in milliseconds. */
  readonly windowMs?: number
  /** The least time between two readings of how a job stands; a test may make it short. */
  readonly leastPollMs?: number
  /** Told as the session goes: when an estimate is replaced, and when a recomputation ends without a run. */
  readonly onEvent?: (event: LiveEditEvent) => void
}

/** How a scene brought in as a file was taken. */
export type ImportedScene = { readonly ok: true; readonly venue: TwinVenueJson } | { readonly ok: false; readonly error: unknown }

/** A session on its way to replacing the one on screen. */
interface Switch {
  readonly label: string
}

interface SessionState {
  readonly session: TwinSessionResponseJson | null
  readonly activeRunId: string | null
  readonly baselineRunId: string | null
  readonly pinnedBaselineRunId: string | null
  readonly pending: PendingEdit | null
  readonly sceneEstimate: SceneEstimate | null
  readonly runs: readonly SessionRun[]
  /** What is being computed, for which no estimate is shown; null when nothing is. */
  readonly computing: string | null
  /** A session is being opened or a new scene computed: no edit may be made. */
  readonly busy: boolean
  readonly failure: string | null
  /** How many edits the gateway has taken in the open session; rises with each, so that what depends on the scene is redrawn. */
  readonly editsTaken: number
}

const START: SessionState = {
  session: null,
  activeRunId: null,
  baselineRunId: null,
  pinnedBaselineRunId: null,
  pending: null,
  sceneEstimate: null,
  runs: [],
  computing: null,
  busy: false,
  failure: null,
  editsTaken: 0,
}

/** The least and the most time between two readings of how a job stands. */
const LEAST_POLL_MS = 250
const MOST_POLL_MS = 2000
/** How often a reading is asked for again when no answer arrives, before the gateway is given up as unreachable. */
const UNREACHABLE_TRIES = 5

export interface LiveEditController {
  readonly session: TwinSessionResponseJson | null
  /** The exact run on screen. */
  readonly activeRunId: string | null
  /** The exact run the active one is read against: the one before it, unless one is pinned. */
  readonly baselineRunId: string | null
  readonly pinnedBaselineRunId: string | null
  readonly pending: PendingEdit | null
  /** The estimate of a scene whose session was opened and whose exact result is not made yet; null when none is. */
  readonly sceneEstimate: SceneEstimate | null
  readonly runs: readonly SessionRun[]
  readonly computing: string | null
  readonly busy: boolean
  readonly failure: string | null
  /** How many edits the gateway has taken in the open session; rises with each. */
  readonly editsTaken: number
  /** An edit may be made: a session is open, its first exact run has been made, and nothing is being computed. */
  readonly ready: boolean
  /** Opens a session on a scene and computes it exactly; false when the gateway refused or could not. */
  open(bundle: TwinSceneBundleJson, label: string): Promise<boolean>
  /** Sends an edit: estimated at once and recomputed exactly. A refused edit is answered as one. */
  submit(groups: readonly EditGroup[], label: string): Promise<EditOutcome>
  /**
   * Makes a change no live edit can carry: opens a session on the scene as it now stands and
   * computes it. An estimate of the new scene is shown at once when `probe` names an edit that
   * changes nothing in it.
   */
  rebuild(
    bundle: TwinSceneBundleJson,
    label: string,
    probe: { readonly patch: LiveEditPatchJson; readonly atS: number } | null,
  ): Promise<boolean>
  /** Computes the session's scene exactly from the beginning, as it stands. */
  runNow(): Promise<boolean>
  /**
   * Opens a session on a scene brought in as a file. The venue the file carries is stored through
   * the gateway when the gateway has no such venue, and only what the gateway took is shown. When
   * any step is refused, the session and the scene on screen are left as they were.
   */
  openImported(bundle: TwinSceneBundleJson, venueDocument: TwinVenueJson | null, label: string): Promise<ImportedScene>
  /** Puts the Live Site of the session's scene back as its factory default has it. */
  restoreSite(): Promise<TwinRestoreSiteResponseJson>
  /** Reads the session again: which venue version its scene names, and the run it shows. */
  refreshSession(): Promise<void>
  /** Keeps one run as the one every later run is read against; null lets each run be read against the one before it. */
  pinBaseline(runId: string | null): void
}

/** The run a finished job made, by what it says of it. */
function runOfJob(job: TwinJobJson): string | null {
  const runId = job.result["run_id"]
  if (typeof runId === "string" && runId !== "") {
    return runId
  }
  return job.target_ref_id === "" ? null : job.target_ref_id
}

/** What a job that ended without a run is called in the console's own words. */
function jobFailureMessage(job: TwinJobJson): string {
  const why: Record<string, string> = {
    ENGINE_UNAVAILABLE: "引擎当前不可用",
    CAPABILITY_MISMATCH: "场景用到了引擎没有的模型",
    SCHEMA_VALIDATION_ERROR: "场景没有通过校验",
  }
  const word = job.error_code !== null ? (why[job.error_code] ?? job.error_code) : job.status
  return `精确计算没有完成（${word}）。可以用「立即应用并重算」再试。`
}

/**
 * The live edits of a twin session. A refusal never reaches the page as a thrown error: it is in
 * `failure`, or in the outcome of the edit that met it.
 */
export function useLiveEditSession(client: GatewayClient, options: LiveEditOptions = {}): LiveEditController {
  const engineBackend = options.engineBackend ?? "python_ref"
  const windowMs = options.windowMs ?? 100
  const leastPollMs = options.leastPollMs ?? LEAST_POLL_MS
  const [state, setState] = useState<SessionState>(START)
  const latest = useRef(state)
  latest.current = state
  const alive = useRef(true)
  const onEvent = useRef(options.onEvent)
  onEvent.current = options.onEvent

  // The number of the next edit of the session, and of the newest edit the gateway has taken.
  const nextSeq = useRef(0)
  const newestAccepted = useRef<number | null>(null)
  // Everything that waits on the gateway for one session is let go when the session is left or computed anew.
  const generation = useRef(0)
  // The session being switched to, while it is not adopted yet: null when the session on screen is simply used.
  const switching = useRef<Switch | null>(null)
  const pollTimer = useRef<number | null>(null)
  const queued = useRef<Promise<unknown>>(Promise.resolve())

  useEffect(() => {
    alive.current = true
    return () => {
      alive.current = false
      generation.current += 1
      switching.current = null
      if (pollTimer.current !== null) {
        window.clearTimeout(pollTimer.current)
      }
    }
  }, [])

  const emit = (event: LiveEditEvent): void => {
    onEvent.current?.(event)
  }

  /** Waits before asking again how something stands, a little longer each time. */
  const wait = (ms: number): Promise<void> =>
    new Promise((resolve) => {
      pollTimer.current = window.setTimeout(() => {
        pollTimer.current = null
        resolve()
      }, ms)
    })

  const nextDelay = (delay: number): number => Math.min(MOST_POLL_MS, Math.max(leastPollMs, delay * 2))

  /** Sends work one piece at a time, in the order it was asked for. */
  const enqueue = <T,>(work: () => Promise<T>): Promise<T> => {
    const run = queued.current.then(work, work)
    queued.current = run.catch(() => undefined)
    return run
  }

  const swapTo = (
    runId: string,
    run: { readonly label: string; readonly kind: SessionRun["kind"] },
    /** Whether an estimate was shown that this run takes the place of. */
    estimated: boolean,
  ): void => {
    if (!alive.current) {
      return
    }
    setState((current) => ({
      ...current,
      pending: null,
      sceneEstimate: switching.current === null ? null : current.sceneEstimate,
      // An edit of the session on screen, ending while another is being switched to, does not end that.
      computing: switching.current?.label ?? null,
      busy: switching.current !== null,
      failure: null,
      activeRunId: runId,
      baselineRunId: current.pinnedBaselineRunId ?? current.activeRunId,
      runs: [...current.runs, { runId, ...run }],
    }))
    emit(estimated ? { type: "replaced", runId, label: run.label } : { type: "computed", runId, label: run.label })
  }

  const fail = (message: string): void => {
    if (alive.current) {
      setState((current) => ({ ...current, pending: null, sceneEstimate: null, computing: null, busy: false, failure: message }))
    }
  }

  /**
   * Another session is opened, or the open one is computed anew: what was shown for the one before
   * is let go. The edits of a session are counted on when the session stays the same.
   */
  const beginSession = (sameSession: boolean): number => {
    generation.current += 1
    newestAccepted.current = null
    // No session is being switched to any more: the one adopted, or the one kept, is the session on screen.
    switching.current = null
    if (!sameSession) {
      nextSeq.current = 0
    }
    return generation.current
  }

  /** An edit is numbered after every edit the session has taken, as the gateway itself counts them. */
  const countFrom = (session: TwinSessionResponseJson): void => {
    nextSeq.current = Math.max(nextSeq.current, session.latest_edit_seq ?? 0)
  }

  /** Whether a session being switched to is still the one being switched to. */
  const isSwitching = (to: Switch): boolean => alive.current && switching.current === to

  /**
   * Starts switching to another session. The page is busy from here on; nothing else of the session
   * on screen is given up — its edits are still counted and its recomputations still followed — until
   * the other session has a run to show.
   */
  const beginSwitch = (label: string): Switch => {
    const to: Switch = { label }
    switching.current = to
    if (alive.current) {
      setState((current) => ({ ...current, busy: true, computing: label, failure: null }))
    }
    return to
  }

  /**
   * The switch did not lead to another session. The session on screen is the one there was, with
   * whatever happened to it meanwhile: an edit of it that ended in the meantime is shown, and one
   * still being recomputed is followed on.
   */
  const endSwitch = (to: Switch, failure: string | null): void => {
    if (!isSwitching(to)) {
      return
    }
    switching.current = null
    setState((current) => ({
      ...current,
      busy: false,
      computing: null,
      sceneEstimate: null,
      failure: failure ?? current.failure,
    }))
  }

  /**
   * Another session takes the place of the one on screen: its edits are counted from where it
   * stands, and the recomputations of the session before are followed no more.
   */
  const adopt = (session: TwinSessionResponseJson): void => {
    beginSession(false)
    countFrom(session)
    setState((current) => ({ ...current, session }))
  }

  /**
   * Reads a job until it ends. Answers the run it made, or null when it made none, was let go
   * with its session, or ended without a run — which is then told of as a failure.
   */
  const awaitJob = async (jobId: string, born: number): Promise<string | null> => {
    let delay = LEAST_POLL_MS
    for (;;) {
      const job = await fetchJob(client, jobId)
      if (!alive.current || born !== generation.current) {
        return null
      }
      if (job.status === "succeeded") {
        const runId = runOfJob(job)
        if (runId === null) {
          fail("精确计算结束了，但没有产生运行。可以用「立即应用并重算」再试。")
        }
        return runId
      }
      if (job.status === "failed" || job.status === "cancelled") {
        fail(jobFailureMessage(job))
        return null
      }
      await wait(delay)
      delay = nextDelay(delay)
    }
  }

  /**
   * Reads the job of a session not adopted yet until it ends. Its failure is the switch's to
   * report, not the session's on screen; null when another session took over meanwhile.
   */
  const awaitSwitchedJob = async (
    jobId: string,
    to: Switch,
  ): Promise<{ readonly runId: string } | { readonly failure: string } | null> => {
    let delay = leastPollMs
    for (;;) {
      const job = await fetchJob(client, jobId)
      if (!isSwitching(to)) {
        return null
      }
      if (job.status === "succeeded") {
        const runId = runOfJob(job)
        return runId === null ? { failure: "精确计算结束了，但没有产生运行。可以用「立即应用并重算」再试。" } : { runId }
      }
      if (job.status === "failed" || job.status === "cancelled") {
        return { failure: jobFailureMessage(job) }
      }
      await wait(delay)
      delay = nextDelay(delay)
    }
  }

  const open = async (bundle: TwinSceneBundleJson, label: string): Promise<boolean> => {
    const born = beginSession(false)
    // A scene opened starts with nothing of the one before: no run kept as the one to compare with.
    setState({ ...START, busy: true })
    try {
      const session = await openSession(client, { bundle, engine_backend: engineBackend, window_ms: windowMs })
      if (!alive.current || born !== generation.current) {
        return false
      }
      countFrom(session)
      setState((current) => ({ ...current, session, computing: label }))
      const job = await runSession(client, session.session_id)
      const runId = await awaitJob(job.job_id, born)
      if (runId === null) {
        return false
      }
      setState((current) => ({
        ...current,
        busy: false,
        computing: null,
        activeRunId: runId,
        runs: [...current.runs, { runId, label, kind: "scene" }],
      }))
      return true
    } catch (error) {
      if (alive.current && born === generation.current) {
        fail(workbenchErrorMessage(error))
      }
      return false
    }
  }

  /** Changes what is shown of the newest edit. */
  const stand = (seq: number, change: Partial<PendingEdit>): void => {
    if (alive.current) {
      setState((current) => (current.pending?.seq === seq ? { ...current, pending: { ...current.pending, ...change } } : current))
    }
  }

  /**
   * Asks the estimate of one edit. An answer for an edit a later one has superseded is let pass,
   * and so is a refusal: the exact recomputation is asked for all the same and reports it.
   */
  const estimateOf = async (sessionId: string, key: number, requestSeq: number, group: EditGroup, baseRunId: string): Promise<void> => {
    try {
      const answer = await estimateEdit(client, sessionId, {
        session_id: sessionId,
        edit_seq: requestSeq,
        base_run_id: baseRunId,
        edit_time_s: group.atS,
        delta_patch: group.patches,
        engine_backend: engineBackend,
      })
      if (alive.current && key === newestAccepted.current) {
        stand(key, { estimate: answer.estimate })
      }
    } catch {
      // The estimate is shown while the exact result is computed; its refusal is the recomputation's to report.
    }
  }

  /**
   * Reads how the recomputation of the newest edit the gateway has taken stands, until it ends or a
   * later edit is taken. A reading that cannot be had is asked for again a few times; a refusal is
   * final, and the edit is then said to have failed.
   */
  const poll = async (sessionId: string, seq: number, label: string, delay: number, tries: number): Promise<void> => {
    let answer: TwinRecomputeResponseJson
    try {
      answer = await recomputeStatus(client, sessionId, seq)
    } catch (error) {
      if (!alive.current || seq !== newestAccepted.current) {
        return
      }
      const unreachable = error instanceof GatewayUnreachableError || (error instanceof GatewayError && error.status === 0)
      if (!unreachable || tries >= UNREACHABLE_TRIES) {
        // Nothing more will be learnt of this recomputation: the page must not wait for ever.
        giveUp(sessionId, seq, error)
        return
      }
      await wait(delay)
      if (alive.current && seq === newestAccepted.current) {
        void poll(sessionId, seq, label, nextDelay(delay), tries + 1)
      }
      return
    }
    if (!alive.current || seq !== newestAccepted.current) {
      return
    }
    if (answer.status === "succeeded") {
      if (answer.run_id !== null && answer.run_id !== "") {
        swapTo(answer.run_id, { label, kind: "edit" }, true)
      } else {
        endWithoutRun(seq, "精确重算结束了，但没有产生运行。")
      }
      return
    }
    if (answer.status === "failed") {
      endWithoutRun(seq, answer.error_message === "" ? "精确重算失败。" : `精确重算失败：${answer.error_message}`)
      return
    }
    if (answer.status === "cancelled") {
      stand(seq, { phase: "cancelled", message: "这次精确重算被取消：之后的一次改动取代了它，或计算被停止。" })
      emit({ type: "cancelled", label })
      return
    }
    stand(seq, { phase: answer.status === "running" ? "running" : "queued" })
    await wait(delay)
    if (alive.current && seq === newestAccepted.current) {
      void poll(sessionId, seq, label, nextDelay(delay), 0)
    }
  }

  /** The recomputation of an edit ended without a run: its estimate is said to have failed, with the gateway's words. */
  const endWithoutRun = (seq: number, message: string): void => {
    stand(seq, { phase: "failed", message })
    emit({ type: "failed", message })
  }

  /**
   * Nothing more can be learnt of an edit's recomputation — the gateway refused to say, or cannot
   * be reached. The page leaves the estimate, and the failure is told of with the way to compute
   * the scene again.
   */
  const giveUp = (sessionId: string, seq: number, error: unknown): void => {
    if (!alive.current || sessionId !== latest.current.session?.session_id) {
      return
    }
    const message = workbenchErrorMessage(error)
    setState((current) =>
      current.pending?.seq === seq
        ? {
            ...current,
            failure: message,
            pending: { ...current.pending, phase: "failed", message: "网关没有再回答这次精确重算的结果。" },
          }
        : { ...current, failure: message },
    )
  }

  const refreshSession = async (): Promise<void> => {
    const sessionId = latest.current.session?.session_id
    if (sessionId === undefined) {
      return
    }
    try {
      const session = await fetchSession(client, sessionId)
      if (alive.current && latest.current.session?.session_id === session.session_id) {
        // The edits of the session are counted from where the gateway says it stands: another
        // client may have taken edits this page knows nothing of.
        countFrom(session)
        setState((current) => ({ ...current, session }))
      }
    } catch {
      // The session is read again after the next edit; what was known of it still stands.
    }
  }

  const submit = (groups: readonly EditGroup[], label: string): Promise<EditOutcome> => {
    const current = latest.current
    const sessionId = current.session?.session_id
    const baseRunId = current.activeRunId
    if (sessionId === undefined || baseRunId === null) {
      return Promise.resolve({
        ok: false,
        error: new GatewayError(0, "NO_SESSION", "no session is open with a run to edit"),
      })
    }
    const seqs = groups.map(() => {
      nextSeq.current += 1
      return nextSeq.current
    })
    const firstSeq = seqs[0]
    const firstGroup = groups[0]
    // The estimate of the first moment is asked for at the same time as its recomputation. Nothing
    // is shown for an edit until the gateway has taken it: an edit it refuses is not an estimate.
    if (firstSeq !== undefined && firstGroup !== undefined) {
      void estimateOf(sessionId, firstSeq, firstSeq, firstGroup, baseRunId)
    }
    return enqueue(async (): Promise<EditOutcome> => {
      for (const [index, group] of groups.entries()) {
        const seq = seqs[index]
        if (seq === undefined) {
          continue
        }
        const edit = {
          session_id: sessionId,
          edit_seq: seq,
          base_run_id: baseRunId,
          edit_time_s: group.atS,
          delta_patch: group.patches,
          engine_backend: engineBackend,
        }
        let answer: TwinLiveEditEstimateJson
        try {
          answer = await recomputeEdit(client, sessionId, edit)
        } catch (error) {
          // The session has taken later edits than this page counted: it is read again, and the
          // next edit is counted from where the session stands.
          if (isSupersededEditRefusal(error)) {
            void refreshSession()
          }
          return { ok: false, error }
        }
        // Taken. It is the edit whose exact result is awaited now; the edit before it is let go,
        // as the gateway has cancelled its recomputation.
        newestAccepted.current = seq
        if (index > 0) {
          void estimateOf(sessionId, seq, seq, group, baseRunId)
        }
        if (alive.current) {
          setState((now) => ({
            ...now,
            failure: null,
            editsTaken: now.editsTaken + 1,
            pending: { seq, label, phase: "queued", estimate: answer.estimate, message: "" },
          }))
        }
        void poll(sessionId, seq, label, leastPollMs, 0)
        // An edit to the place makes the gateway a new version of the venue: the session names it now.
        if (group.patches.some((patch) => patch.target_kind === "obstacle" || patch.target_kind === "route")) {
          void refreshSession()
        }
      }
      return { ok: true }
    })
  }

  /**
   * Makes a change no live edit can carry by opening a session on the scene as it now stands.
   * The session on screen is left alone until the new one has computed its scene: should the
   * gateway refuse the scene, or fail to run it, the session on screen is still the one in use,
   * its edits still counted and its recomputations still followed.
   */
  const rebuild = async (
    bundle: TwinSceneBundleJson,
    label: string,
    probe: { readonly patch: LiveEditPatchJson; readonly atS: number } | null,
  ): Promise<boolean> => {
    const previousRun = latest.current.activeRunId
    const to = beginSwitch(label)
    try {
      const session = await openSession(client, { bundle, engine_backend: engineBackend, window_ms: windowMs })
      if (!isSwitching(to)) {
        return false
      }
      if (probe !== null) {
        // The scene's estimate is shown at once. It is asked with the edit number one, which the
        // gateway does not keep, since an estimate stores nothing.
        setState((current) => ({ ...current, sceneEstimate: { label, estimate: null } }))
        void estimateSceneOf(session.session_id, probe, previousRun ?? "none", to)
      }
      const job = await runSession(client, session.session_id)
      const made = await awaitSwitchedJob(job.job_id, to)
      if (!isSwitching(to) || made === null) {
        return false
      }
      if ("failure" in made) {
        endSwitch(to, made.failure)
        return false
      }
      // The scene is computed: its session takes the place of the one before.
      adopt(session)
      swapTo(made.runId, { label, kind: "edit" }, probe !== null)
      return true
    } catch (error) {
      endSwitch(to, workbenchErrorMessage(error))
      return false
    }
  }

  /** Asks the estimate of a scene whose session was just opened, and shows it while its exact result is computed. */
  const estimateSceneOf = async (
    sessionId: string,
    probe: { readonly patch: LiveEditPatchJson; readonly atS: number },
    baseRunId: string,
    to: Switch,
  ): Promise<void> => {
    try {
      const answer = await estimateEdit(client, sessionId, {
        session_id: sessionId,
        edit_seq: 1,
        base_run_id: baseRunId,
        edit_time_s: probe.atS,
        delta_patch: [probe.patch],
        engine_backend: engineBackend,
      })
      if (isSwitching(to)) {
        setState((current) =>
          current.sceneEstimate === null ? current : { ...current, sceneEstimate: { ...current.sceneEstimate, estimate: answer.estimate } },
        )
      }
    } catch {
      // The estimate is a courtesy shown while the exact result is computed; its refusal is the run's to report.
    }
  }

  /**
   * Opens a session on a scene brought in as a file. The venue the file carries is stored through
   * the gateway when the gateway has no such venue, and only what the gateway took is shown. The
   * session on screen is left alone until the new one has computed its scene: when any step is
   * refused, that session and the scene on screen are as they were.
   */
  const openImported = async (
    bundle: TwinSceneBundleJson,
    venueDocument: TwinVenueJson | null,
    label: string,
  ): Promise<ImportedScene> => {
    const to = beginSwitch(label)
    /** Another session took over while this scene was being brought in: nothing more is done. */
    const left = (): ImportedScene => ({ ok: false, error: new GatewayError(0, "LEFT", "another session was opened while this scene was brought in") })
    let venue: TwinVenueJson
    try {
      venue = (await fetchVenueDocument(client, bundle.venue.venue_id, bundle.venue.version)).venue
    } catch (missing) {
      if (venueDocument === null) {
        endSwitch(to, null)
        return { ok: false, error: missing }
      }
      // The venue the file carries is stored through the gateway first, which holds it to the
      // contract: only what the gateway took is shown.
      try {
        venue = (await saveVenue(client, { ...venueDocument, venue_id: bundle.venue.venue_id, version: bundle.venue.version })).venue
      } catch (error) {
        endSwitch(to, null)
        return { ok: false, error }
      }
    }
    if (!isSwitching(to)) {
      return left()
    }
    try {
      const session = await openSession(client, { bundle, engine_backend: engineBackend, window_ms: windowMs })
      if (!isSwitching(to)) {
        return left()
      }
      const job = await runSession(client, session.session_id)
      const made = await awaitSwitchedJob(job.job_id, to)
      if (!isSwitching(to) || made === null) {
        return left()
      }
      if ("failure" in made) {
        endSwitch(to, made.failure)
        return { ok: false, error: new GatewayError(0, "NO_RUN", made.failure) }
      }
      adopt(session)
      // A scene brought in is another scene: no run of the one before is kept to read it against.
      setState(() => ({
        ...START,
        session,
        activeRunId: made.runId,
        runs: [{ runId: made.runId, label, kind: "scene" }],
      }))
      return { ok: true, venue }
    } catch (error) {
      endSwitch(to, null)
      return { ok: false, error }
    }
  }

  const runNow = async (): Promise<boolean> => {
    const sessionId = latest.current.session?.session_id
    if (sessionId === undefined) {
      return false
    }
    // The same session is computed again: its edits go on being counted from where they stand.
    const born = beginSession(true)
    if (alive.current) {
      setState((current) => ({ ...current, pending: null, sceneEstimate: null, computing: "立即应用并重算", busy: true, failure: null }))
    }
    try {
      const job = await runSession(client, sessionId)
      const runId = await awaitJob(job.job_id, born)
      if (runId === null) {
        return false
      }
      swapTo(runId, { label: "立即应用并重算", kind: "edit" }, false)
      return true
    } catch (error) {
      if (alive.current && born === generation.current) {
        fail(workbenchErrorMessage(error))
      }
      return false
    }
  }

  const restore = async (): Promise<TwinRestoreSiteResponseJson> => {
    const sessionId = latest.current.session?.session_id
    if (sessionId === undefined) {
      throw new GatewayError(0, "NO_SESSION", "no session is open")
    }
    return restoreSite(client, sessionId)
  }

  const pinBaseline = (runId: string | null): void => {
    setState((current) =>
      runId === null
        ? { ...current, pinnedBaselineRunId: null, baselineRunId: current.runs.at(-2)?.runId ?? null }
        : { ...current, pinnedBaselineRunId: runId, baselineRunId: runId },
    )
  }

  return {
    ...state,
    ready: state.session !== null && state.activeRunId !== null && !state.busy,
    open,
    submit,
    rebuild,
    runNow,
    openImported,
    restoreSite: restore,
    refreshSession,
    pinBaseline,
  }
}
