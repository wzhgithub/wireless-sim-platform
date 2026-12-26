import { render, screen, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { CollapsibleSection } from "./CollapsibleSection"
import { SubNavAnchors } from "./SubNavAnchors"

describe("a collapsible section", () => {
  it("is open until it is folded, and keeps what it holds in place where it cannot be seen", async () => {
    render(
      <CollapsibleSection id="curves" label="随时间的曲线">
        <p>曲线内容</p>
      </CollapsibleSection>,
    )

    const region = screen.getByRole("region", { name: "随时间的曲线" })
    const fold = within(region).getByRole("button", { name: "折叠「随时间的曲线」" })
    const content = document.getElementById("curves-content")
    expect(fold.getAttribute("aria-expanded")).toBe("true")
    expect(content?.hidden).toBe(false)

    await userEvent.click(fold)

    expect(screen.getByRole("button", { name: "展开「随时间的曲线」" }).getAttribute("aria-expanded")).toBe("false")
    // Folded is the HTML's own `hidden`: hidden for a person and for a test alike.
    expect(document.getElementById("curves-content")?.hidden).toBe(true)
  })

  it("starts folded when the page asks for it", () => {
    render(
      <CollapsibleSection id="stations" label="基站" defaultOpen={false}>
        <p>基站内容</p>
      </CollapsibleSection>,
    )

    expect(document.getElementById("stations-content")?.hidden).toBe(true)
  })
})

describe("the anchors that lead down a page", () => {
  const scrolled: Element[] = []

  beforeEach(() => {
    scrolled.length = 0
    Element.prototype.scrollIntoView = function scrollIntoView(this: Element) {
      scrolled.push(this)
    }
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it("take the page to the section each one names, and mark the one gone to", async () => {
    render(
      <>
        <SubNavAnchors anchors={[{ id: "viewport", label: "场景视图" }, { id: "curves", label: "曲线" }]} />
        <h2 id="curves">曲线</h2>
      </>,
    )

    const navigation = screen.getByRole("navigation", { name: "页面内导航" })
    await userEvent.click(within(navigation).getByRole("link", { name: "曲线" }))

    expect(scrolled).toEqual([document.getElementById("curves")])
    expect(within(navigation).getByRole("link", { name: "曲线" }).getAttribute("aria-current")).toBe("location")
    expect(within(navigation).getByRole("link", { name: "场景视图" }).getAttribute("aria-current")).toBeNull()
    expect(within(navigation).getByRole("link", { name: "曲线" }).getAttribute("href")).toBe("#curves")
  })
})
