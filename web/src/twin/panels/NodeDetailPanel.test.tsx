import { render, screen, within } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { playbackDetailFixture } from "../api/twinFixtures"
import { NodeDetailPanel, prbSpansOfSlot } from "./NodeDetailPanel"

const detail = playbackDetailFixture(120, "ue-004")

describe("one node's detail in one window", () => {
  it("shows the blocks the node was given in the slot being stepped through", () => {
    render(<NodeDetailPanel detail={detail} slotIndex={2} slotTimeS={12.002} loading={false} />)

    const allocation = screen.getByRole("img", { name: "时隙资源分配" })
    // Slot 2 holds the second grant of the fixture: four blocks from the third.
    expect(allocation.querySelector('[data-prb-span="3-4"]')).not.toBeNull()
    expect(allocation.getAttribute("aria-description")).toContain("4 个资源块")
    expect(allocation.querySelector('[data-prb-span="0-4"]')).toBeNull()
    expect(screen.getByRole("region", { name: "逐时隙明细" }).textContent).toContain("12.002")
  })

  it("says when the slot gave the node no block, as the scheduler left it", () => {
    render(<NodeDetailPanel detail={detail} slotIndex={7} slotTimeS={12.007} loading={false} />)

    const allocation = screen.getByRole("img", { name: "时隙资源分配" })
    expect(allocation.querySelector("[data-prb-span]")).toBeNull()
    expect(allocation.getAttribute("aria-description")).toContain("没有分配")
  })

  it("lists the packets of the window one by one, with whether each arrived intact and why one did not", () => {
    render(<NodeDetailPanel detail={detail} slotIndex={0} slotTimeS={12} loading={false} />)

    const table = screen.getByRole("table", { name: "逐包记录" })
    const rows = within(table).getAllByRole("row")
    expect(rows).toHaveLength(3)
    expect(rows[1]?.textContent).toContain("video")
    expect(rows[1]?.textContent).toContain("送达")
    expect(rows[2]?.textContent).toContain("CRC_FAILED")
    expect(rows[2]?.textContent).toContain("p-2")
  })

  it("says the run kept no record of blocks or packets where it kept none", () => {
    render(
      <NodeDetailPanel
        detail={{ run_id: "run-1", window_idx: 120, node_id: "ue-004", prb_allocations: [], packets: [] }}
        slotIndex={0}
        slotTimeS={12}
        loading={false}
      />,
    )

    expect(screen.getByText("这次运行没有保留这一窗口的资源块分配与逐包记录。")).toBeDefined()
    expect(screen.queryByRole("table", { name: "逐包记录" })).toBeNull()
  })

  it("says the detail is being read while it is", () => {
    render(<NodeDetailPanel detail={null} slotIndex={0} slotTimeS={12} loading />)

    expect(screen.getByRole("status").textContent).toContain("读取")
  })
})

describe("the blocks given in a slot", () => {
  it("are told by where each starts and how long it is", () => {
    expect(prbSpansOfSlot(playbackDetailFixture(120, "ue-004").prb_allocations, 4)).toEqual([
      { start: 6, count: 4 },
    ])
    expect(prbSpansOfSlot(playbackDetailFixture(120, "ue-004").prb_allocations, 1)).toEqual([])
  })
})
