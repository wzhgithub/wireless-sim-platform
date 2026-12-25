import { act, render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { GatewayError } from "../../api/gatewayClient"
import {
  ToastProvider,
  ToastStack,
  estimateReplacedNotice,
  estimateStartedNotice,
  realtimeDisconnectedNotice,
  realtimeStaleNotice,
  siteLockedRefusal,
  useToasts,
} from "./ToastStack"

/** A button that posts the notice it was given. */
function Trigger({ notice, label }: { readonly notice: Parameters<ReturnType<typeof useToasts>["push"]>[0]; readonly label: string }) {
  const { push } = useToasts()
  return (
    <button
      type="button"
      onClick={() => {
        push(notice)
      }}
    >
      {label}
    </button>
  )
}

function renderToasts(...buttons: readonly [notice: Parameters<ReturnType<typeof useToasts>["push"]>[0], label: string][]) {
  return render(
    <ToastProvider>
      {buttons.map(([notice, label]) => (
        <Trigger key={label} notice={notice} label={label} />
      ))}
      <ToastStack />
    </ToastProvider>,
  )
}

// The notices time themselves, so the tests move the clock themselves; the pointer's own delay
// moves with it.
const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })

beforeEach(() => {
  // The clock is the test's to move, and keeps walking with the real one in between, as a reader
  // of the page would see it: what waits for the page to change still sees it change.
  vi.useFakeTimers({ shouldAdvanceTime: true })
})

afterEach(() => {
  vi.useRealTimers()
})

describe("the notices the twin shows", () => {
  it("say that a number is an estimate, and again when the engine's exact result has replaced it", async () => {
    renderToasts([estimateStartedNotice(), "estimate"], [estimateReplacedNotice("run-9"), "replaced"])

    await user.click(screen.getByRole("button", { name: "estimate" }))
    expect((await screen.findByRole("status")).textContent).toContain("估算")
    expect(screen.getByRole("status").textContent).toContain("精确重算")

    await user.click(screen.getByRole("button", { name: "replaced" }))
    const statuses = screen.getAllByRole("status")
    expect(statuses[1]?.textContent).toContain("精确结果")
    expect(statuses[1]?.textContent).toContain("run-9")
  })

  it("warn, as an alert, that the Live Site's boundary refused a change — and say so only of that refusal", async () => {
    renderToasts([
      siteLockedRefusal(
        new GatewayError(403, "SITE_BOUNDARY_LOCKED", "the obstacle belongs to a Live Site", {}),
      ) ?? estimateStartedNotice(),
      "locked",
    ])

    await user.click(screen.getByRole("button", { name: "locked" }))

    const alert = await screen.findByRole("alert")
    expect(alert.textContent).toContain("现场")
    expect(alert.textContent).toContain("只读")

    // Another refusal is not the boundary's: a forbidden request of another kind raises no such alert.
    expect(siteLockedRefusal(new GatewayError(403, "FORBIDDEN", "not yours", {}))).toBeNull()
    expect(siteLockedRefusal(new GatewayError(404, "SITE_BOUNDARY_LOCKED", "no such thing", {}))).toBeNull()
    expect(siteLockedRefusal(new Error("SITE_BOUNDARY_LOCKED"))).toBeNull()
  })

  it("warn when the live data grows stale, and when its connection ends", async () => {
    renderToasts([realtimeStaleNotice("site-lab-01"), "stale"], [realtimeDisconnectedNotice("site-lab-01"), "gone"])

    await user.click(screen.getByRole("button", { name: "stale" }))
    expect((await screen.findByRole("alert")).textContent).toContain("过期")
    expect(screen.getByRole("alert").textContent).toContain("site-lab-01")

    await user.click(screen.getByRole("button", { name: "gone" }))
    expect(screen.getAllByRole("alert")[1]?.textContent).toContain("断开")
  })
})

describe("the stack of notices", () => {
  it("keeps a notice only as long as it is worth reading, and a failure until it is dismissed", async () => {
    renderToasts([estimateStartedNotice(), "estimate"], [siteLockedRefusal(new GatewayError(403, "SITE_BOUNDARY_LOCKED", "x", {})) ?? estimateStartedNotice(), "locked"])

    await user.click(screen.getByRole("button", { name: "estimate" }))
    await user.click(screen.getByRole("button", { name: "locked" }))
    expect(screen.getAllByRole("status")).toHaveLength(1)
    expect(screen.getAllByRole("alert")).toHaveLength(1)

    act(() => {
      vi.advanceTimersByTime(7000)
    })
    expect(screen.queryByRole("status")).toBeNull()
    expect(screen.getAllByRole("alert")).toHaveLength(1)

    await user.click(screen.getByRole("button", { name: "关闭提示" }))
    expect(screen.queryByRole("alert")).toBeNull()
  })
})
