import { fireEvent, render, screen, within } from "@testing-library/react"
import type { ReactElement } from "react"
import { describe, expect, it, vi } from "vitest"
import { ViewportHUD } from "./ViewportHUD"

/** The controls over a viewport, with a record of what each was asked to do. */
function hud({ pipShown = false, fullscreen = false, azimuthDeg = 0 }: { readonly pipShown?: boolean; readonly fullscreen?: boolean; readonly azimuthDeg?: number } = {}): ReactElement {
  return (
    <ViewportHUD
      azimuthDeg={azimuthDeg}
      compat={false}
      pipShown={pipShown}
      onPreset={vi.fn()}
      onZoom={vi.fn()}
      onReset={vi.fn()}
      onTogglePip={vi.fn()}
      onSwapPip={vi.fn()}
      onToggleCompat={vi.fn()}
      fullscreen={fullscreen}
      onToggleFullscreen={vi.fn()}
    />
  )
}

describe("the controls over a viewport", () => {
  it("name the six views in one toolbar, each with the key that takes the viewport to it where it has one", () => {
    const onPreset = vi.fn()
    render(
      <ViewportHUD
        azimuthDeg={0}
        compat={false}
        pipShown={false}
        onPreset={onPreset}
        onZoom={vi.fn()}
        onReset={vi.fn()}
        onTogglePip={vi.fn()}
        onSwapPip={vi.fn()}
        onToggleCompat={vi.fn()}
        fullscreen={false}
        onToggleFullscreen={vi.fn()}
      />,
    )
    const views = screen.getByRole("toolbar", { name: "视图控制" })

    expect(views.getAttribute("aria-orientation")).toBe("vertical")
    expect(within(views).getAllByRole("button").map((button) => button.textContent)).toEqual(["总览1", "街区近景", "滨河", "俯视2", "跟随3", "角落4"])
    // The four views that have a key show it as a key; the two that were added later ask for none.
    expect(within(views).getAllByText("1").map((key) => key.tagName)).toEqual(["KBD"])
    expect(within(views).getAllByText("2").map((key) => key.tagName)).toEqual(["KBD"])
    expect(within(views).getAllByText("3").map((key) => key.tagName)).toEqual(["KBD"])
    expect(within(views).getAllByText("4").map((key) => key.tagName)).toEqual(["KBD"])
    expect(views.querySelectorAll("kbd")).toHaveLength(4)

    fireEvent.click(within(views).getByRole("button", { name: "跟随3" }))
    expect(onPreset).toHaveBeenCalledWith("follow")
    fireEvent.click(within(views).getByRole("button", { name: "滨河" }))
    expect(onPreset).toHaveBeenLastCalledWith("riverside")
  })

  it("gather the tools that work the view in a second toolbar, each reached by its name", () => {
    const onZoom = vi.fn()
    const onReset = vi.fn()
    const onTogglePip = vi.fn()
    const onToggleCompat = vi.fn()
    const onToggleFullscreen = vi.fn()
    render(
      <ViewportHUD
        azimuthDeg={0}
        compat={false}
        pipShown={false}
        onPreset={vi.fn()}
        onZoom={onZoom}
        onReset={onReset}
        onTogglePip={onTogglePip}
        onSwapPip={vi.fn()}
        onToggleCompat={onToggleCompat}
        fullscreen={false}
        onToggleFullscreen={onToggleFullscreen}
      />,
    )
    const tools = screen.getByRole("toolbar", { name: "视图工具" })

    fireEvent.click(within(tools).getByRole("button", { name: "放大" }))
    fireEvent.click(within(tools).getByRole("button", { name: "缩小" }))
    expect(onZoom.mock.calls).toEqual([[1.25], [1 / 1.25]])

    fireEvent.click(within(tools).getByRole("button", { name: "复位视角" }))
    expect(onReset).toHaveBeenCalledTimes(1)

    const fullscreenButton = within(tools).getByRole("button", { name: "全屏" })
    expect(fullscreenButton.getAttribute("aria-pressed")).toBe("false")
    fireEvent.click(fullscreenButton)
    expect(onToggleFullscreen).toHaveBeenCalledTimes(1)

    // The small view is closed: the control says so by offering to show it, and there is no way to swap it.
    const toggle = within(tools).getByRole("button", { name: "显示小窗" })
    expect(toggle.getAttribute("aria-pressed")).toBe("false")
    fireEvent.click(toggle)
    expect(onTogglePip).toHaveBeenCalledTimes(1)
    expect(within(tools).queryByRole("button", { name: "主视角与小窗互换" })).toBeNull()

    fireEvent.click(within(tools).getByRole("checkbox", { name: "二维兼容模式" }))
    expect(onToggleCompat).toHaveBeenCalledWith(true)
  })

  it("say that the small view is open, and offer to swap it with the main one, while it is shown", () => {
    const onTogglePip = vi.fn()
    const onSwapPip = vi.fn()
    render(
      <ViewportHUD
        azimuthDeg={0}
        compat={false}
        pipShown
        onPreset={vi.fn()}
        onZoom={vi.fn()}
        onReset={vi.fn()}
        onTogglePip={onTogglePip}
        onSwapPip={onSwapPip}
        onToggleCompat={vi.fn()}
        fullscreen={false}
        onToggleFullscreen={vi.fn()}
      />,
    )
    const tools = screen.getByRole("toolbar", { name: "视图工具" })

    expect(within(tools).getByRole("button", { name: "关闭小窗" }).getAttribute("aria-pressed")).toBe("true")
    expect(within(tools).queryByRole("button", { name: "显示小窗" })).toBeNull()
    fireEvent.click(within(tools).getByRole("button", { name: "主视角与小窗互换" }))
    expect(onSwapPip).toHaveBeenCalledTimes(1)
    fireEvent.click(within(tools).getByRole("button", { name: "关闭小窗" }))
    expect(onTogglePip).toHaveBeenCalledTimes(1)
  })

  it("name the full-screen control as the way back while the viewport is full screen", () => {
    render(hud({ fullscreen: true }))

    expect(screen.getByRole("button", { name: "退出全屏" }).getAttribute("aria-pressed")).toBe("true")
    expect(screen.queryByRole("button", { name: "全屏" })).toBeNull()
  })

  it("read the compass in whole degrees, as a status that is named", () => {
    render(hud({ azimuthDeg: 47.6 }))

    const compass = screen.getByRole("status", { name: "指南针" })
    expect(compass.textContent).toBe("48°")
  })
})

describe("how the controls over a viewport are drawn", () => {
  /** Every pill of the controls: the toolbar of the named views, and the three groups of the tools. */
  const pills = (): readonly HTMLElement[] => {
    const views = screen.getByRole("toolbar", { name: "视图控制" })
    const tools = screen.getByRole("toolbar", { name: "视图工具" })
    return [views, ...[...tools.children].filter((child): child is HTMLElement => child instanceof HTMLElement)]
  }

  it("are pills of glass, as the reference page draws its own: the panel's white seen through a blur, with a hairline, a soft shadow and its own corners", () => {
    render(hud())

    expect(pills()).toHaveLength(4)
    for (const pill of pills()) {
      expect(pill.className).toMatch(/\bbackdrop-blur-\[/)
      expect(pill.className).toMatch(/\bbg-card\/\d+/)
      expect(pill.className).toMatch(/\bborder-card\/\d+/)
      expect(pill.className).toMatch(/\bshadow-tile\b/)
      expect(pill.className).toMatch(/\brounded-tile\b/)
    }
    // The compass is a pill of the same glass.
    expect(screen.getByRole("status", { name: "指南针" }).className).toMatch(/\bbackdrop-blur-\[/)
  })

  it("stand where the reference page's do: the named views at the top left under the compass, leaving the top right to the small view", () => {
    render(hud())

    expect(screen.getByRole("status", { name: "指南针" }).className).toMatch(/\bleft-3 top-3\b/)
    expect(screen.getByRole("toolbar", { name: "视图控制" }).className).toMatch(/\bleft-3 top-12\b/)
    expect(screen.getByRole("toolbar", { name: "视图工具" }).className).toMatch(/\bbottom-10 right-3\b/)
  })
})
