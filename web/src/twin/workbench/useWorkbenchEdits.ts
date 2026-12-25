/**
 * The edits of a workbench session, as one list that everything else reads (features 36–39 and
 * 62).
 *
 * Every change a person makes on the workbench is one edit, and every edit is handled the same
 * way here:
 *
 * - It is written into the list at once, so that what is shown changes the moment a control is
 *   used. The scene as it stands is the scene as it was opened with the list folded over it.
 * - A *live* edit is then sent to the gateway, which answers an estimate and the engine's exact
 *   result. Should the gateway refuse it, the edit is taken out of the list again: a refused edit
 *   is part of no scene.
 * - An edit no live edit can carry — a parameter of a control policy, how a terminal moves, a
 *   timed move or a reading — is made by opening a session on the scene as it then stands.
 *
 * To undo is to ask the gateway for the opposite of an edit, at the moment the edit was made: as
 * a patch is applied to the scene the value it replaced is kept, and those values, in the opposite
 * order, put the gateway's scene back. When an edit is undone that the open session's scene was
 * made with, the session is opened again on the scene as it then stands instead. To redo is to
 * send the edit again. Every one of these is itself sent through the gateway like any other
 * change, so the scene the gateway holds and the scene the workbench shows remain one scene.
 *
 * An edit that would change what belongs to a venue's Live Site is refused here before any request
 * leaves the page.
 */

import { useEffect, useMemo, useRef, useState } from "react"
import type { TwinSceneBundleJson, TwinVenueJson } from "../api/types"
import type { Toasts } from "../shared/ToastStack"
import { estimateReplacedNotice } from "../shared/ToastStack"
import { draftBundle, estimateProbePatch, foldEdits, initialDraft, lockedViolation, undoGroups } from "./liveEditModel"
import type { WorkbenchDraft, WorkbenchEdit } from "./liveEditModel"
import { useCommandHistory } from "./useCommandHistory"
import type { LiveEditController, LiveEditEvent } from "./useLiveEditSession"
import { workbenchErrorMessage } from "./workbenchApi"
import { siteLockedRefusal } from "../shared/ToastStack"

/** The scene as it was opened, before any edit of this session: the scene and the venue it was made in. */
export interface OpenedScene {
  readonly bundle: TwinSceneBundleJson
  readonly venue: TwinVenueJson
}

export interface WorkbenchEditsOptions {
  readonly scene: OpenedScene | null
  readonly live: LiveEditController
  /** The virtual time a change made now takes effect at. */
  readonly editTime: () => number
  readonly toasts: Toasts
  /** Tells of each edit as the gateway takes it, so that the page can redraw what depends on the scene. */
  readonly onEdited?: (edit: WorkbenchEdit, outcome: "sent" | "refused" | "scene") => void
}

export interface WorkbenchEdits {
  /** The scene as it stands, with every edit that stands written into it. */
  readonly draft: WorkbenchDraft | null
  readonly canUndo: boolean
  readonly canRedo: boolean
  /** Makes an edit. */
  commit(edit: WorkbenchEdit): Promise<void>
  /** Undoes the last `count` edits. */
  undo(count?: number): Promise<void>
  /** Makes the last `count` undone edits again. */
  redo(count?: number): Promise<void>
  /** Takes every edit back: the scene as it was opened. */
  restoreDefaults(): Promise<void>
}

/** The notices the session tells the page of. */
export function tellOfEvent(event: LiveEditEvent, toasts: Toasts): void {
  if (event.type === "replaced") {
    toasts.push(estimateReplacedNotice(event.runId))
  } else if (event.type === "computed") {
    toasts.push({ tone: "success", title: "精确计算完成", body: `场景已按当前状态重新计算（运行 ${event.runId}）。` })
  } else if (event.type === "failed") {
    toasts.push({ tone: "error", title: "精确重算失败", body: event.message })
  } else {
    toasts.push({
      tone: "warning",
      title: "精确重算已取消",
      body: "画面上的数字是改动之前那次运行的精确结果，不是这次改动的；可以用「立即应用并重算」重新计算。",
    })
  }
}

/** The list of a session's edits, and the scene they make. */
export function useWorkbenchEdits({ scene, live, editTime, toasts, onEdited }: WorkbenchEditsOptions): WorkbenchEdits {
  const history = useCommandHistory<WorkbenchEdit>()
  /** How many of the standing edits the open session's scene was made with; the rest were sent to it as live edits. */
  const realized = useRef(0)
  /** A change no live edit can carry: a session is to be opened on the scene as it stands. */
  const [rebuildRequest, setRebuildRequest] = useState<{ readonly label: string } | null>(null)
  const liveRef = useRef(live)
  liveRef.current = live
  const edited = useRef(onEdited)
  edited.current = onEdited

  const folded = useMemo(
    () => (scene === null ? null : foldEdits(initialDraft(scene.bundle, scene.venue), history.applied)),
    [scene, history.applied],
  )
  const draft = folded?.draft ?? null
  const draftRef = useRef<WorkbenchDraft | null>(null)
  draftRef.current = draft

  useEffect(() => {
    if (scene !== null) {
      history.clear()
      realized.current = 0
    }
    // A scene opened starts with no edits; the history is not what brings that about.
  }, [scene])

  /** Says why an edit the gateway refused was refused, in the console's own words. */
  const refuse = (error: unknown, label: string): void => {
    const locked = siteLockedRefusal(error)
    if (locked !== null) {
      toasts.push({ ...locked, body: `${label}：这项改动属于现场（Live Site），网关已拒绝（403）。现场设备只被读取，不被修改。` })
      return
    }
    toasts.push({ tone: "error", title: `${label}没有生效`, body: workbenchErrorMessage(error) })
  }

  /** Asks for a session to be opened on the scene as it stands, with everything it now holds. */
  const rebuildAsItStands = (label: string): void => {
    setRebuildRequest({ label })
  }

  // A session is opened on the scene as it stands, with an estimate of it shown at once.
  useEffect(() => {
    const request = rebuildRequest
    const session = liveRef.current
    if (request === null || !session.ready || scene === null || folded === null || session.session === null) {
      return
    }
    setRebuildRequest(null)
    const count = history.applied.length
    const atS = editTime()
    const probe = estimateProbePatch(folded.draft, atS)
    void session
      .rebuild(
        draftBundle(folded.draft, { bundleId: scene.bundle.bundle_id, name: scene.bundle.name, description: scene.bundle.description }, session.session.venue),
        request.label,
        probe === null ? null : { patch: probe, atS },
      )
      .then((opened) => {
        if (opened) {
          realized.current = count
          return
        }
        // No session was opened on the change: it is part of no scene, and is taken back.
        history.forget(...history.applied.slice(realized.current).flatMap((edit) => (edit.kind === "live" ? [] : [edit.id])))
      })
    // Only a request brings this about; the scene it opens is read as it stands at that moment.
  }, [rebuildRequest])

  const commit = async (edit: WorkbenchEdit): Promise<void> => {
    const session = liveRef.current
    if (!session.ready) {
      return
    }
    if (edit.kind !== "live") {
      history.apply(edit)
      edited.current?.(edit, "scene")
      setRebuildRequest({ label: edit.label })
      return
    }
    const violation = draftRef.current === null ? null : lockedViolation(draftRef.current, edit.groups.flatMap((group) => group.patches))
    if (violation !== null) {
      toasts.push({
        tone: "error",
        title: "现场设备只读",
        body: `${violation} 属于现场（Live Site），只被读取，不被修改；「${edit.label}」没有发出。`,
      })
      return
    }
    history.apply(edit)
    const outcome = await session.submit(edit.groups, edit.label)
    if (outcome.ok) {
      edited.current?.(edit, "sent")
      return
    }
    // A refused edit changed nothing, in the gateway's scene or in this one.
    history.forget(edit.id)
    edited.current?.(edit, "refused")
    refuse(outcome.error, edit.label)
  }

  const undo = async (count = 1): Promise<void> => {
    const session = liveRef.current
    if (!session.ready || folded === null) {
      return
    }
    const steps = folded.steps
    const undone = history.undo(count)
    if (undone.length === 0) {
      return
    }
    const label = undone.length === 1 ? `撤销：${undone[0]?.label ?? ""}` : `撤销 ${undone.length} 项改动`
    const firstIndex = steps.length - undone.length
    if (firstIndex < realized.current) {
      rebuildAsItStands(label)
      return
    }
    const outcome = await session.submit(undoGroups(steps.slice(firstIndex)), label)
    if (!outcome.ok) {
      refuse(outcome.error, label)
      // The gateway's scene is not what this one is: it is opened again as this one stands.
      rebuildAsItStands(label)
    }
  }

  const redo = async (count = 1): Promise<void> => {
    const session = liveRef.current
    if (!session.ready) {
      return
    }
    const redone = history.redo(count)
    if (redone.length === 0) {
      return
    }
    // The edits made again follow those that stand: that is where they start.
    const firstIndex = history.applied.length
    if (firstIndex < realized.current || redone.some((edit) => edit.kind !== "live")) {
      rebuildAsItStands(`重做：${redone[0]?.label ?? ""}`)
      return
    }
    const groups = redone.flatMap((edit) => (edit.kind === "live" ? edit.groups : []))
    if (groups.length === 0) {
      return
    }
    const outcome = await session.submit(groups, "重做")
    if (!outcome.ok) {
      history.forget(...redone.map((edit) => edit.id))
      refuse(outcome.error, "重做")
    }
  }

  const restoreDefaults = async (): Promise<void> => {
    await undo(history.applied.length)
  }

  return { draft, canUndo: history.canUndo, canRedo: history.canRedo, commit, undo, redo, restoreDefaults }
}
