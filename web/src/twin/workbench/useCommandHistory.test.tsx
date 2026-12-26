import { act, renderHook } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { historyReducer, useCommandHistory } from "./useCommandHistory"

interface Edit {
  readonly id: number
}

describe("the stack of a workbench's edits", () => {
  it("undoes the last edits and makes them again in the order they were made", () => {
    const { result } = renderHook(() => useCommandHistory<Edit>())
    act(() => result.current.apply({ id: 1 }, { id: 2 }, { id: 3 }))
    expect(result.current.canUndo).toBe(true)
    expect(result.current.canRedo).toBe(false)
    let undone: readonly Edit[] = []
    act(() => {
      undone = result.current.undo(2)
    })
    expect(undone).toEqual([{ id: 2 }, { id: 3 }])
    expect(result.current.applied).toEqual([{ id: 1 }])
    expect(result.current.canRedo).toBe(true)
    let redone: readonly Edit[] = []
    act(() => {
      redone = result.current.redo()
    })
    expect(redone).toEqual([{ id: 2 }])
    expect(result.current.applied.map((edit) => edit.id)).toEqual([1, 2])
    act(() => result.current.redo(5))
    expect(result.current.applied.map((edit) => edit.id)).toEqual([1, 2, 3])
    expect(result.current.canRedo).toBe(false)
  })

  it("never changes the stack it was given", () => {
    const before = { applied: [{ id: 1 }], undone: [] }
    const after = historyReducer(before, { type: "undo", count: 1 })
    expect(before.applied).toHaveLength(1)
    expect(after).toEqual({ applied: [], undone: [{ id: 1 }] })
    expect(historyReducer(after, { type: "undo", count: 3 })).toBe(after)
  })

  it("forgets an edit the gateway refused, whether it stands or was undone", () => {
    const refused = historyReducer({ applied: [{ id: 1 }, { id: 2 }], undone: [{ id: 3 }] }, { type: "forget", ids: [2, 3] })
    expect(refused).toEqual({ applied: [{ id: 1 }], undone: [] })
  })

  it("makes an edit again only once: one applied while it is still undone leaves the undone side", () => {
    const again = historyReducer({ applied: [{ id: 1 }], undone: [{ id: 2 }] }, { type: "apply", edits: [{ id: 2 }] })
    expect(again).toEqual({ applied: [{ id: 1 }, { id: 2 }], undone: [] })
  })
})
