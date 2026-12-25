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
 * **The newest edit is the one that counts.** A later edit supersedes an earlier one: the gateway
 * cancels the earlier recomputation, and an answer that arrives for an earlier edit — its estimate
 * or the state of its job — is let pass, since it no longer describes the scene. The requests
 * themselves are sent one after another, so that the gateway writes the edits into its scene in
 * the order they were made.
 *
 * **A refused edit changed nothing.** When the gateway refuses an edit — because it would change
 * what belongs to a Live Site, or names something the scene has not — the caller is told, and
 * takes the edit out of what it holds as the scene. The scene the workbench shows is then again
 * the scene the gateway holds.
 *
 * A change no live edit can carry is made by opening a session on the scene as it then stands
 * (`rebuild`); an estimate is still shown at once, asked of the new session with an edit that
 * changes nothing. The run a session starts from, and the one shown after an explicit request,
 * are computed by `open` and `runNow`.
 */

import { useEffect, useRef, useState } from "react"
import { GatewayError } from "../../api/gatewayClient"
import type { GatewayClient } from "../../api/gatewayClient"
import type {
  LiveEditPatchJson,
  TwinRecomputeResponseJson,
  TwinSceneBundleJson,
  TwinSessionResponseJson,
} from "../api/types"
import type { EstimateJson, TwinJobJson, TwinLiveEditEstimateJson, TwinRestoreSiteResponseJson } from "./workbenchApi"
import {
  estimateEdit,
  fetchJob,
  fetchSession,
  openSession,
  recomputeEdit,
  recomputeStatus,
  restoreSite,
  runSession,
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
  /** Told as the session goes: when an estimate is replaced, and when a recomputation ends without a run. */
  readonly onEvent?: (event: LiveEditEvent) => void
}

interface SessionState {
  readonly session: TwinSessionResponseJson | null
  readonly activeRunId: string | null
  readonly baselineRunId: string | null
  readonly pinnedBaselineRunId: string | null
  readonly pending: PendingEdit | null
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
  runs: [],
  computing: null,
  busy: false,
  failure: null,
  editsTaken: 0,
}

/** The least and the most time between two readings of how a job stands. */
const LEAST_POLL_MS = 250
const MOST_POLL_MS = 2000

export interface LiveEditController {
  readonly session: TwinSessionResponseJson | null
  /** The exact run on screen. */
  readonly activeRunId: string | null
  /** The exact run the active one is read against: the one before it, unless one is pinned. */
  readonly baselineRunId: string | null
  readonly pinnedBaselineRunId: string | null
  readonly pending: PendingEdit | null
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
  const [state, setState] = useState<SessionState>(START)
  const latest = useRef(state)
  latest.current = state
  const alive = useRef(true)
  const onEvent = useRef(options.onEvent)
  onEvent.current = options.onEvent

  // The number of the next edit of the session, and of the newest edit whose result is awaited.
  const nextSeq = useRef(0)
  const newestSeq = useRef<number | null>(null)
  // Everything that waits on the gateway for one session is let go when another is opened.
  const generation = useRef(0)
  const pollTimer = useRef<number | null>(null)
  const queued = useRef<Promise<unknown>>(Promise.resolve())

  useEffect(() => {
    alive.current = true
    return () => {
      alive.current = false
      generation.current += 1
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

  const nextDelay = (delay: number): number => Math.min(MOST_POLL_MS, delay * 2)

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
      computing: null,
      busy: false,
      failure: null,
      activeRunId: runId,
      baselineRunId: current.pinnedBaselineRunId ?? current.activeRunId,
      runs: [...current.runs, { runId, ...run }],
    }))
    emit(estimated ? { type: "replaced", runId, label: run.label } : { type: "computed", runId, label: run.label })
  }

  const fail = (message: string): void => {
    if (alive.current) {
      setState((current) => ({ ...current, pending: null, computing: null, busy: false, failure: message }))
    }
  }

  /** A new session is being opened: what was shown for the one before is let go. */
  const beginSession = (): number => {
    generation.current += 1
    nextSeq.current = 0
    newestSeq.current = null
    return generation.current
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

  const open = async (bundle: TwinSceneBundleJson, label: string): Promise<boolean> => {
    const born = beginSession()
    setState({ ...START, pinnedBaselineRunId: latest.current.pinnedBaselineRunId, busy: true })
    try {
      const session = await openSession(client, { bundle, engine_backend: engineBackend, window_ms: windowMs })
      if (!alive.current || born !== generation.current) {
        return false
      }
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
      if (alive.current && key === newestSeq.current) {
        stand(key, { estimate: answer.estimate })
      }
    } catch {
      // The estimate is shown while the exact result is computed; its refusal is the recomputation's to report.
    }
  }

  /** Reads how the newest edit's recomputation stands until it ends or a later edit supersedes it. */
  const poll = async (sessionId: string, seq: number, label: string, delay: number): Promise<void> => {
    let answer: TwinRecomputeResponseJson
    try {
      answer = await recomputeStatus(client, sessionId, seq)
    } catch (error) {
      // A gateway that cannot be reached just now is asked again; one that has forgotten the edit is not.
      if (!alive.current || seq !== newestSeq.current || (error instanceof GatewayError && error.status !== 0)) {
        return
      }
      await wait(delay)
      if (alive.current && seq === newestSeq.current) {
        void poll(sessionId, seq, label, nextDelay(delay))
      }
      return
    }
    if (!alive.current || seq !== newestSeq.current) {
      return
    }
    if (answer.status === "succeeded") {
      if (answer.run_id !== null && answer.run_id !== "") {
        swapTo(answer.run_id, { label, kind: "edit" }, true)
      } else {
        const message = "精确重算结束了，但没有产生运行。"
        stand(seq, { phase: "failed", message })
        emit({ type: "failed", message })
      }
      return
    }
    if (answer.status === "failed") {
      const message = answer.error_message === "" ? "精确重算失败。" : `精确重算失败：${answer.error_message}`
      stand(seq, { phase: "failed", message })
      emit({ type: "failed", message })
      return
    }
    if (answer.status === "cancelled") {
      stand(seq, { phase: "cancelled", message: "这次精确重算被取消：之后的一次改动取代了它，或计算被停止。" })
      emit({ type: "cancelled", label })
      return
    }
    stand(seq, { phase: answer.status === "running" ? "running" : "queued" })
    await wait(delay)
    if (alive.current && seq === newestSeq.current) {
      void poll(sessionId, seq, label, nextDelay(delay))
    }
  }

  const refreshSession = async (): Promise<void> => {
    const sessionId = latest.current.session?.session_id
    if (sessionId === undefined) {
      return
    }
    try {
      const session = await fetchSession(client, sessionId)
      if (alive.current && latest.current.session?.session_id === session.session_id) {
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
    const newest = seqs[seqs.length - 1] as number
    newestSeq.current = newest
    if (alive.current) {
      setState((now) => ({
        ...now,
        failure: null,
        // What was estimated before is still the best reading there is until the new estimate arrives.
        pending: { seq: newest, label, phase: "estimating", estimate: now.pending?.estimate ?? null, message: "" },
      }))
    }
    return enqueue(async (): Promise<EditOutcome> => {
      for (const [index, group] of groups.entries()) {
        const seq = seqs[index] as number
        const edit = {
          session_id: sessionId,
          edit_seq: seq,
          base_run_id: baseRunId,
          edit_time_s: group.atS,
          delta_patch: group.patches,
          engine_backend: engineBackend,
        }
        // The first moment's estimate is asked for at the same time as its recomputation; a later
        // one once the gateway has taken the moment before it, so that it is asked of the scene as it then stands.
        const estimate = index === 0 ? estimateOf(sessionId, seq, seq, group, baseRunId) : null
        let answer: TwinLiveEditEstimateJson
        try {
          answer = await recomputeEdit(client, sessionId, edit)
        } catch (error) {
          if (alive.current && seq === newestSeq.current) {
            setState((now) => ({ ...now, pending: null }))
          }
          return { ok: false, error }
        }
        if (alive.current) {
          setState((now) => ({ ...now, editsTaken: now.editsTaken + 1 }))
        }
        if (alive.current && seq === newestSeq.current) {
          if (estimate === null) {
            void estimateOf(sessionId, seq, seq, group, baseRunId)
          }
          stand(seq, { phase: "queued", estimate: answer.estimate })
          void poll(sessionId, seq, label, LEAST_POLL_MS)
        }
        // An edit to the place makes the gateway a new version of the venue: the session names it now.
        if (group.patches.some((patch) => patch.target_kind === "obstacle" || patch.target_kind === "route")) {
          void refreshSession()
        }
      }
      return { ok: true }
    })
  }

  const rebuild = async (
    bundle: TwinSceneBundleJson,
    label: string,
    probe: { readonly patch: LiveEditPatchJson; readonly atS: number } | null,
  ): Promise<boolean> => {
    const previousRun = latest.current.activeRunId
    const previousSession = latest.current.session
    const born = beginSession()
    if (alive.current) {
      setState((current) => ({ ...current, pending: null, computing: label, busy: true, failure: null }))
    }
    /** No session was opened on the change, or its run was not made: the session before is the one still edited. */
    const keepPreviousSession = (): void => {
      if (alive.current && born === generation.current) {
        setState((current) => ({ ...current, session: previousSession }))
      }
    }
    try {
      const session = await openSession(client, { bundle, engine_backend: engineBackend, window_ms: windowMs })
      if (!alive.current || born !== generation.current) {
        return false
      }
      if (probe !== null) {
        // The key 0 stands for the scene as a whole; the gateway is asked with the edit number one,
        // which it does not keep, since an estimate stores nothing.
        newestSeq.current = 0
        setState((current) => ({
          ...current,
          session,
          pending: { seq: 0, label, phase: "running", estimate: current.pending?.estimate ?? null, message: "" },
        }))
        void estimateOf(session.session_id, 0, 1, { atS: probe.atS, patches: [probe.patch] }, previousRun ?? "none")
      } else {
        newestSeq.current = null
        setState((current) => ({ ...current, session }))
      }
      const job = await runSession(client, session.session_id)
      const runId = await awaitJob(job.job_id, born)
      if (runId === null) {
        keepPreviousSession()
        return false
      }
      swapTo(runId, { label, kind: "edit" }, probe !== null)
      return true
    } catch (error) {
      if (alive.current && born === generation.current) {
        fail(workbenchErrorMessage(error))
        keepPreviousSession()
      }
      return false
    }
  }

  const runNow = async (): Promise<boolean> => {
    const sessionId = latest.current.session?.session_id
    if (sessionId === undefined) {
      return false
    }
    const born = beginSession()
    if (alive.current) {
      setState((current) => ({ ...current, pending: null, computing: "立即应用并重算", busy: true, failure: null }))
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
    restoreSite: restore,
    refreshSession,
    pinBaseline,
  }
}
