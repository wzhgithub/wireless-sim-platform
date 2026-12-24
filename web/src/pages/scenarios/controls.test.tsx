/**
 * The number field's settled rule (the contract a page's own refusal listens
 * to): what a draft must look like for the field to vouch for it, and what the
 * field reports — in text, and through `onSettledChange` — when it cannot.
 *
 * The drafts a test writes are the drafts the browser hands over: a number
 * input keeps only what its own sanitisation lets through, so text that is no
 * number reaches the field the same way an emptied field does.
 */

import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it, vi } from "vitest"
import { fireEvent } from "@testing-library/react"
import { FoldCard, NumberField } from "./controls"

describe("the number field's settled rule", () => {
  it("reads an empty draft of a field the document gives no value for as untouched: nothing invalid, nothing reported", async () => {
    const user = userEvent.setup()
    const onCommit = vi.fn()
    const onSettledChange = vi.fn()
    render(
      <NumberField
        label="CPU 工作进程上限"
        value={undefined}
        onCommit={onCommit}
        min={1}
        step={1}
        onSettledChange={onSettledChange}
      />,
    )
    const field = screen.getByLabelText("CPU 工作进程上限") as HTMLInputElement
    expect(field.value).toBe("")
    expect(field.getAttribute("aria-invalid")).toBeNull()
    expect(screen.queryByText("请输入一个数字。")).toBeNull()
    expect(onSettledChange).toHaveBeenLastCalledWith(true)

    // A number the field can vouch for commits, and keeps the field settled.
    await user.type(field, "3")
    expect(onCommit).toHaveBeenCalledWith(3)
    expect(onSettledChange).toHaveBeenLastCalledWith(true)
    expect(field.getAttribute("aria-invalid")).toBeNull()
  })

  it("reports an emptied field the document still gives a value for, and commits nothing for it", async () => {
    const user = userEvent.setup()
    const onCommit = vi.fn()
    const onSettledChange = vi.fn()
    render(
      <NumberField
        label="GPU 推理槽位"
        value={1}
        onCommit={onCommit}
        min={1}
        step={1}
        onSettledChange={onSettledChange}
      />,
    )
    expect(onSettledChange).toHaveBeenLastCalledWith(true)

    await user.clear(screen.getByLabelText("GPU 推理槽位"))

    const field = screen.getByLabelText("GPU 推理槽位") as HTMLInputElement
    expect(field.getAttribute("aria-invalid")).toBe("true")
    expect(screen.getByText("请输入一个数字。")).toBeDefined()
    expect(onSettledChange).toHaveBeenLastCalledWith(false)
    expect(onCommit).not.toHaveBeenCalled()
  })

  it("reports a draft that is no number the way it reports an emptied one", async () => {
    const onCommit = vi.fn()
    // The draft is set directly: the browser's own sanitisation has already had
    // its say on what a number input keeps, and this is what it hands the field.
    // The document still gives the field a value, so the emptied draft is a
    // report, not the untouched state an empty field with no value is.
    render(<NumberField label="种子" value={4} onCommit={onCommit} />)
    fireEvent.change(screen.getByLabelText("种子"), { target: { value: "abc" } })

    expect(screen.getByLabelText("种子").getAttribute("aria-invalid")).toBe("true")
    expect(screen.getByText("请输入一个数字。")).toBeDefined()
    expect(onCommit).not.toHaveBeenCalled()
  })

  it("reports a draft below the field's least value, in whole numbers when the step asks for them", async () => {
    const user = userEvent.setup()
    const onCommit = vi.fn()
    render(
      <NumberField label="CPU 工作进程上限" value={undefined} onCommit={onCommit} min={1} step={1} />,
    )
    await user.type(screen.getByLabelText("CPU 工作进程上限"), "0")

    expect(screen.getByText("请输入不小于 1 的整数。")).toBeDefined()
    expect(onCommit).not.toHaveBeenCalled()

    // Without a whole-number step the same draft carries the plain sentence.
    render(<NumberField label="时长" value={undefined} onCommit={onCommit} min={1} />)
    await user.type(screen.getByLabelText("时长"), "0.5")

    expect(screen.getByText("请输入不小于 1 的数字。")).toBeDefined()
    expect(onCommit).not.toHaveBeenCalled()
  })
})

describe("a card of the editor's rail", () => {
  it("a card of the editor's rail shows what it holds until its chevron folds it, and unfolds again", async () => {
    const user = userEvent.setup()
    render(
      <FoldCard label="画像" active={false}>
        <input aria-label="画像名称" />
      </FoldCard>,
    )
    const fold = screen.getByRole("button", { name: "收起画像" })
    const content = document.getElementById(fold.getAttribute("aria-controls") ?? "")
    expect(content?.hidden).toBe(false)

    await user.click(fold)

    // What is folded is out of the page for a reader too, as the HTML `hidden` attribute says.
    expect(content?.hidden).toBe(true)
    expect(screen.queryByRole("textbox", { name: "画像名称" })).toBeNull()

    await user.click(screen.getByRole("button", { name: "展开画像" }))

    expect(content?.hidden).toBe(false)
    expect(screen.getByLabelText("画像名称")).toBeDefined()
  })
})
