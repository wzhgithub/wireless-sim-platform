import { render, screen, within } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { playbackDetailFixture } from "../api/twinFixtures"
import { NodeDetailPanel, prbSpansOfSlot } from "./NodeDetailPanel"

const detail = playbackDetailFixture(120, "ue-004")

/** The second window of the run in the fixture's sense: it starts at 12.0 s and holds slots 12000 to 12099. */
const WINDOW = { index: 120, startS: 12 }

describe("one node's detail in one window", () => {
  it("shows the blocks the node was given in the slot being stepped through, in a window other than the first", () => {
    // The engine numbers slots across the whole run: the third slot of this window is slot 12002.
    expect(playbackDetailFixture(WINDOW.index, "ue-004").prb_allocations.map((entry) => entry.slot_index)).toEqual([
      12000, 12002, 12004, 12006, 12008,
    ])
    render(<NodeDetailPanel detail={detail} windowStartS={WINDOW.startS} slotsPerWindow={100} slotIndex={2} slotTimeS={12.002} loading={false} />)

    const allocation = screen.getByRole("img", { name: "时隙资源分配" })
    // Slot 2 holds the second grant of the fixture: four blocks from the third.
    expect(allocation.querySelector('[data-prb-span="3-4"]')).not.toBeNull()
    expect(allocation.getAttribute("aria-description")).toContain("4 个资源块")
    expect(allocation.querySelector('[data-prb-span="0-4"]')).toBeNull()
    expect(screen.getByRole("region", { name: "逐时隙明细" }).textContent).toContain("12.002")
  })

  it("shows the blocks of the last slot of the window that was scheduled, the fifth grant", () => {
    render(<NodeDetailPanel detail={detail} windowStartS={WINDOW.startS} slotsPerWindow={100} slotIndex={8} slotTimeS={12.008} loading={false} />)

    expect(screen.getByRole("img", { name: "时隙资源分配" }).querySelector('[data-prb-span="12-4"]')).not.toBeNull()
  })

  it("shows the blocks of the first slot of the first window of a run, where both numberings agree", () => {
    render(<NodeDetailPanel detail={playbackDetailFixture(0, "ue-004")} windowStartS={0} slotsPerWindow={100} slotIndex={0} slotTimeS={0} loading={false} />)

    expect(screen.getByRole("img", { name: "时隙资源分配" }).querySelector('[data-prb-span="0-4"]')).not.toBeNull()
  })

  it("says when the slot gave the node no block, as the scheduler left it", () => {
    render(<NodeDetailPanel detail={detail} windowStartS={WINDOW.startS} slotsPerWindow={100} slotIndex={7} slotTimeS={12.007} loading={false} />)

    const allocation = screen.getByRole("img", { name: "时隙资源分配" })
    expect(allocation.querySelector("[data-prb-span]")).toBeNull()
    expect(allocation.getAttribute("aria-description")).toContain("没有分配")
  })

  it("lists the packets of the window one by one, with whether each arrived intact and why one did not", () => {
    render(<NodeDetailPanel detail={detail} windowStartS={WINDOW.startS} slotsPerWindow={100} slotIndex={0} slotTimeS={12} loading={false} />)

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
        windowStartS={WINDOW.startS}
        slotsPerWindow={100}
        slotIndex={0}
        slotTimeS={12}
        loading={false}
      />,
    )

    expect(screen.getByText("这次运行没有保留这一窗口的资源块分配与逐包记录。")).toBeDefined()
    expect(screen.queryByRole("table", { name: "逐包记录" })).toBeNull()
  })

  it("says the detail is being read while it is", () => {
    render(<NodeDetailPanel detail={null} windowStartS={WINDOW.startS} slotsPerWindow={100} slotIndex={0} slotTimeS={12} loading />)

    expect(screen.getByRole("status").textContent).toContain("读取")
  })
})

describe("the blocks given in a slot", () => {
  const allocations = playbackDetailFixture(120, "ue-004").prb_allocations

  it("are found by the slot's place in the window, whatever the engine numbers it across the run", () => {
    // The fifth grant of window 120 stands in slot 12008: four blocks from the twelfth.
    expect(prbSpansOfSlot(allocations, 8, { startS: 12, slotsPerWindow: 100 })).toEqual([{ start: 12, count: 4 }])
    expect(prbSpansOfSlot(allocations, 4, { startS: 12, slotsPerWindow: 100 })).toEqual([{ start: 6, count: 4 }])
    expect(prbSpansOfSlot(allocations, 1, { startS: 12, slotsPerWindow: 100 })).toEqual([])
    // A number counted from the window's start names no slot of this window.
    expect(prbSpansOfSlot(allocations, 12002, { startS: 12, slotsPerWindow: 100 })).toEqual([])
  })

  it("are stepped through in order when the run's slots are not a millisecond and its numbers fit no window of a hundred", () => {
    // Half-millisecond slots: window 120 holds 24000 to 24199, and its five grants are numbered from 24000.
    const halfMillisecond = playbackDetailFixture(120, "ue-004", 0.0005).prb_allocations
    expect(halfMillisecond.map((entry) => entry.slot_index)).toEqual([24000, 24002, 24004, 24006, 24008])

    // A step goes from one slot the node was scheduled in to the next.
    expect(prbSpansOfSlot(halfMillisecond, 0, { startS: 12, slotsPerWindow: 100 })).toEqual([{ start: 0, count: 4 }])
    expect(prbSpansOfSlot(halfMillisecond, 2, { startS: 12, slotsPerWindow: 100 })).toEqual([{ start: 6, count: 4 }])
    // Beyond the slots that were scheduled in the window, nothing is shown.
    expect(prbSpansOfSlot(halfMillisecond, 60, { startS: 12, slotsPerWindow: 100 })).toEqual([])
  })

  it("are told by where each starts and how long it is", () => {
    expect(allocations.every((entry) => entry.prb_count === 4)).toBe(true)
    expect(prbSpansOfSlot(allocations, 0, { startS: 12, slotsPerWindow: 100 })).toEqual([{ start: 0, count: 4 }])
  })
})
