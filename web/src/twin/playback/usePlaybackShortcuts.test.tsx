import { fireEvent, render, screen } from "@testing-library/react"
import type { ReactElement } from "react"
import { describe, expect, it, vi } from "vitest"
import { isTypingTarget, playbackActionOfKey, usePlaybackShortcuts } from "./usePlaybackShortcuts"
import type { PlaybackShortcutHandlers } from "./usePlaybackShortcuts"

function Probe({ handlers }: { readonly handlers: PlaybackShortcutHandlers }): ReactElement {
  usePlaybackShortcuts(handlers)
  return (
    <div>
      <input aria-label="搜索终端" />
      <select aria-label="筛选">
        <option value="all">全部</option>
      </select>
      <textarea aria-label="备注" />
      <div aria-label="可编辑" contentEditable suppressContentEditableWarning />
      <button type="button">一个按钮</button>
    </div>
  )
}

describe("what a key asks of the playback", () => {
  it.each([
    [" ", "toggle"],
    ["Escape", "escape"],
    ["ArrowRight", "step-on"],
    ["ArrowLeft", "step-back"],
    ["1", "camera:overview"],
    ["2", "camera:top-down"],
    ["3", "camera:follow"],
    ["4", "camera:corner"],
  ])('the "%s" key asks for %s', (key, expected) => {
    expect(describe(playbackActionOfKey(key))).toBe(expected)
  })

  it.each(["ArrowUp", "ArrowDown", "a", "5", "0", "Enter", "Tab", ""])('the "%s" key asks for nothing', (key) => {
    expect(playbackActionOfKey(key)).toBeNull()
  })

  function describe(action: ReturnType<typeof playbackActionOfKey>): string {
    if (action === null) {
      return "nothing"
    }
    return action.kind === "step" ? `step-${action.delta > 0 ? "on" : "back"}` : action.kind === "camera" ? `camera:${action.preset}` : action.kind
  }
})

describe("where the person is typing", () => {
  it("is a field or anything editable, and not a button or the page", () => {
    const of = (label: string): boolean => isTypingTarget(screen.getByLabelText(label))

    render(
      <>
        <input aria-label="搜索终端" />
        <select aria-label="筛选">
          <option value="all">全部</option>
        </select>
        <textarea aria-label="备注" />
        <div aria-label="可编辑" contentEditable suppressContentEditableWarning />
        <button type="button">一个按钮</button>
      </>,
    )

    expect(of("搜索终端")).toBe(true)
    expect(of("筛选")).toBe(true)
    expect(of("备注")).toBe(true)
    expect(of("可编辑")).toBe(true)
    expect(isTypingTarget(screen.getByRole("button", { name: "一个按钮" }))).toBe(false)
    expect(isTypingTarget(document.body)).toBe(false)
    expect(isTypingTarget(null)).toBe(false)
  })
})

describe("the keys of the playback in a page", () => {
  const handlers = (): PlaybackShortcutHandlers => ({
    onTogglePlay: vi.fn(),
    onStep: vi.fn(),
    onEscape: vi.fn(),
    onCameraKey: vi.fn(),
  })

  it("work wherever the person is on the page", () => {
    const given = handlers()
    render(<Probe handlers={given} />)

    fireEvent.keyDown(document.body, { key: " " })
    fireEvent.keyDown(document.body, { key: "ArrowRight" })
    fireEvent.keyDown(document.body, { key: "ArrowLeft" })
    fireEvent.keyDown(document.body, { key: "2" })
    fireEvent.keyDown(document.body, { key: "Escape" })
    fireEvent.keyDown(window, { key: " " })

    expect(given.onTogglePlay).toHaveBeenCalledTimes(2)
    expect(given.onStep).toHaveBeenNthCalledWith(1, 1)
    expect(given.onStep).toHaveBeenNthCalledWith(2, -1)
    expect(given.onCameraKey).toHaveBeenCalledWith("top-down")
    expect(given.onEscape).toHaveBeenCalledTimes(1)
  })

  it.each(["搜索终端", "筛选", "备注", "可编辑"])("are kept from the playback while the person is typing in %s", (label) => {
    const given = handlers()
    render(<Probe handlers={given} />)

    const field = screen.getByLabelText(label)
    fireEvent.keyDown(field, { key: " " })
    fireEvent.keyDown(field, { key: "ArrowRight" })
    fireEvent.keyDown(field, { key: "3" })

    expect(given.onTogglePlay).not.toHaveBeenCalled()
    expect(given.onStep).not.toHaveBeenCalled()
    expect(given.onCameraKey).not.toHaveBeenCalled()
    // Escape too belongs to the field the person is typing in.
    expect(given.onEscape).not.toHaveBeenCalled()
  })

  it("do nothing once the page is gone", () => {
    const given = handlers()
    const { unmount } = render(<Probe handlers={given} />)
    unmount()

    fireEvent.keyDown(document.body, { key: " " })

    expect(given.onTogglePlay).not.toHaveBeenCalled()
  })
})
