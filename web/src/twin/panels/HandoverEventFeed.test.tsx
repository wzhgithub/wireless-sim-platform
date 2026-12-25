import { fireEvent, render, screen, within } from "@testing-library/react"
import { describe, expect, it, vi } from "vitest"
import { playbackEventsFixture } from "../api/twinFixtures"
import type { HandoverEventRecordJson } from "../api/types"
import { HandoverEventFeed } from "./HandoverEventFeed"

const handoverMarkers = playbackEventsFixture().filter((event) => event.kind === "handover")
const inWindow: readonly HandoverEventRecordJson[] = [
  { sim_time_s: 10, node_id: "ue-001", previous_station_id: "gnb-01", target_station_id: "gnb-02", reason: "A3" },
]

describe("the feed of cell handovers", () => {
  it("lists each handover of the run with the terminal, the station it left and the one it joined", () => {
    render(<HandoverEventFeed markers={handoverMarkers} inWindow={inWindow} simTimeS={0} onJump={() => undefined} />)

    const feed = screen.getByRole("region", { name: "小区切换" })
    const rows = within(feed).getAllByRole("listitem")
    expect(rows).toHaveLength(1)
    expect(rows[0]?.textContent).toContain("00:10.0")
    expect(rows[0]?.textContent).toContain("ue-001")
    expect(rows[0]?.textContent).toContain("gnb-01")
    expect(rows[0]?.textContent).toContain("gnb-02")
  })

  it("takes the playhead to a handover, and chooses its terminal, when one is chosen", () => {
    const onJump = vi.fn()
    render(<HandoverEventFeed markers={handoverMarkers} inWindow={inWindow} simTimeS={0} onJump={onJump} />)

    fireEvent.click(screen.getByRole("button", { name: /跳到 00:10\.0/ }))

    expect(onJump).toHaveBeenCalledWith(10, "ue-001")
  })

  it("tells a handover the playhead has passed from one still to come", () => {
    const { rerender } = render(<HandoverEventFeed markers={handoverMarkers} inWindow={inWindow} simTimeS={5} onJump={() => undefined} />)
    expect(within(screen.getByRole("region", { name: "小区切换" })).getByText("未到")).toBeDefined()

    rerender(<HandoverEventFeed markers={handoverMarkers} inWindow={inWindow} simTimeS={12} onJump={() => undefined} />)
    expect(within(screen.getByRole("region", { name: "小区切换" })).getByText("已到")).toBeDefined()
  })

  it("says when the run has no handover at all", () => {
    render(<HandoverEventFeed markers={[]} inWindow={[]} simTimeS={0} onJump={() => undefined} />)

    expect(screen.getByText("本次运行没有小区切换。")).toBeDefined()
  })
})
