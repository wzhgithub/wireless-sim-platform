/**
 * The stack of a workbench's edits, so that they can be undone and made again (feature 62).
 *
 * An edit is kept as it was made and is never changed; undoing moves it from the edits that stand
 * to those that were undone, and making it again moves it back in the order it had. Nothing is
 * copied or patched in place: each change answers a new stack, so that what was shown for a stack
 * is still what that stack holds. An edit the gateway refused is forgotten from both sides, since
 * it never became part of the scene.
 */

import { useCallback, useState } from "react"

export interface CommandHistory<E> {
  /** The edits that stand, in the order they were made. */
  readonly applied: readonly E[]
  /** The edits that were undone, in the order they were made: the first of them is made again first. */
  readonly undone: readonly E[]
}

export type HistoryAction<E> =
  | { readonly type: "apply"; readonly edits: readonly E[] }
  | { readonly type: "undo"; readonly count: number }
  | { readonly type: "redo"; readonly count: number }
  | { readonly type: "forget"; readonly ids: readonly number[] }
  | { readonly type: "clear" }

/** The stack after one change was made to it. */
export function historyReducer<E extends { readonly id: number }>(
  state: CommandHistory<E>,
  action: HistoryAction<E>,
): CommandHistory<E> {
  switch (action.type) {
    case "apply": {
      // An edit made again after it was undone is not among the undone any more.
      const ids = new Set(action.edits.map((edit) => edit.id))
      return { applied: [...state.applied, ...action.edits], undone: state.undone.filter((edit) => !ids.has(edit.id)) }
    }
    case "undo": {
      const count = Math.max(0, Math.min(action.count, state.applied.length))
      if (count === 0) {
        return state
      }
      const taken = state.applied.slice(state.applied.length - count)
      return { applied: state.applied.slice(0, state.applied.length - count), undone: [...state.undone, ...taken] }
    }
    case "redo": {
      const count = Math.max(0, Math.min(action.count, state.undone.length))
      if (count === 0) {
        return state
      }
      // The edit undone first is made again first, as a person retraces their steps backwards.
      const taken = state.undone.slice(0, count)
      return { applied: [...state.applied, ...taken], undone: state.undone.slice(count) }
    }
    case "forget": {
      const forgotten = new Set(action.ids)
      return {
        applied: state.applied.filter((edit) => !forgotten.has(edit.id)),
        undone: state.undone.filter((edit) => !forgotten.has(edit.id)),
      }
    }
    case "clear":
      return { applied: [], undone: [] }
  }
}

export interface CommandHistoryControls<E> extends CommandHistory<E> {
  readonly canUndo: boolean
  readonly canRedo: boolean
  /** Adds edits to those that stand. */
  apply(...edits: readonly E[]): void
  /** Undoes the last `count` edits and answers them, the last undone last; empty when there is nothing to undo. */
  undo(count?: number): readonly E[]
  /** Makes the last `count` undone edits again and answers them in the order they were made; empty when there is nothing. */
  redo(count?: number): readonly E[]
  /** Forgets edits the gateway refused: they never became part of the scene. */
  forget(...ids: readonly number[]): void
  /** Forgets every edit, standing and undone. */
  clear(): void
}

/** The stack of a workbench's edits. */
export function useCommandHistory<E extends { readonly id: number }>(): CommandHistoryControls<E> {
  const [state, setState] = useState<CommandHistory<E>>({ applied: [], undone: [] })

  const apply = useCallback((...edits: readonly E[]): void => {
    if (edits.length > 0) {
      setState((current) => historyReducer(current, { type: "apply", edits }))
    }
  }, [])
  const undo = useCallback(
    (count = 1): readonly E[] => {
      const taken = state.applied.slice(Math.max(0, state.applied.length - Math.max(0, count)))
      if (taken.length > 0) {
        setState((current) => historyReducer(current, { type: "undo", count }))
      }
      return taken
    },
    [state.applied],
  )
  const redo = useCallback(
    (count = 1): readonly E[] => {
      const taken = state.undone.slice(0, Math.max(0, count))
      if (taken.length > 0) {
        setState((current) => historyReducer(current, { type: "redo", count }))
      }
      return taken
    },
    [state.undone],
  )
  const forget = useCallback((...ids: readonly number[]): void => {
    setState((current) => historyReducer(current, { type: "forget", ids }))
  }, [])
  const clear = useCallback((): void => {
    setState((current) => historyReducer(current, { type: "clear" }))
  }, [])

  return { ...state, canUndo: state.applied.length > 0, canRedo: state.undone.length > 0, apply, undo, redo, forget, clear }
}
