import { fireEvent, render, screen, within } from "@testing-library/react"
import { describe, expect, it, vi } from "vitest"
import { HANDOVER, OCCLUSION, playbackMetaFixture, terminalSampleFixture } from "../api/twinFixtures"
import { SCRIPT_PREVIEW_LABEL } from "../shared/scriptPreviewMotion"
import { PrbLoadBar, SHARE_GROUNDS } from "./PrbLoadBar"
import { TerminalLiveStrip } from "./TerminalLiveStrip"

describe("a station's load over a window, as a meter", () => {
  it("says its measure to a reader who hears the page as well as to one who sees it", () => {
    render(<PrbLoadBar utilization={0.436} label="gnb-01 的 PRB 负载" />)
    const meter = screen.getByRole("meter", { name: "gnb-01 的 PRB 负载" })
    expect(meter.getAttribute("aria-valuemin")).toBe("0")
    expect(meter.getAttribute("aria-valuemax")).toBe("100")
    expect(meter.getAttribute("aria-valuenow")).toBe("44")
    expect(meter.getAttribute("aria-valuetext")).toBe("44%")
    // The number is written beside the meter, for a reader who sees the page.
    expect(screen.getByText("44%")).toBeDefined()
  })

  it("reads nothing measured as a dash, and gives the meter no value to read", () => {
    render(<PrbLoadBar utilization={null} />)
    const meter = screen.getByRole("meter", { name: "PRB 负载" })
    expect(meter.getAttribute("aria-valuenow")).toBeNull()
    expect(meter.getAttribute("aria-valuetext")).toBe("—")
    expect(screen.getByText("—")).toBeDefined()
  })

  it.each([
    [1.4, 100],
    [-0.2, 0],
    [Number.NaN, 0],
    [1, 100],
    [0, 0],
  ])("shows a share of %s as %i percent, within what a meter can show", (share, percent) => {
    render(<PrbLoadBar utilization={share} />)
    expect(screen.getByRole("meter", { name: "PRB 负载" }).getAttribute("aria-valuenow")).toBe(String(percent))
  })

  it("is stacked where the blocks are divided: one share for each terminal they were given to, and the rest left idle", () => {
    render(
      <PrbLoadBar
        utilization={0.3}
        label="gnb-01 的 PRB 分配"
        shares={[
          { label: "ue-001", value: 0.2, slot: 0 },
          { label: "ue-002", value: 0.1, slot: 1 },
        ]}
      />,
    )
    const meter = screen.getByRole("meter", { name: "gnb-01 的 PRB 分配" })
    expect(meter.getAttribute("aria-valuenow")).toBe("30")
    const shares = Array.from(meter.querySelectorAll("[data-share]"))
    expect(shares.map((share) => share.getAttribute("data-share"))).toEqual(["ue-001", "ue-002", "空闲"])
    expect(shares.map((share) => Number(share.getAttribute("data-share-of-bar")))).toEqual([0.2, 0.1, 0.7])
    // Each share is told apart by its colour as well as by its name, and the name is written beside the bar.
    expect(new Set(shares.slice(0, 2).map((share) => share.getAttribute("data-slot"))).size).toBe(2)
    expect(within(meter).queryByText("ue-001")).toBeNull()
    expect(screen.getByText("ue-001").closest(".twin-monitor-prb-legend")).not.toBeNull()
  })

  it("leaves nothing idle where the shares fill the bar, and shows no more than the bar where they overrun it", () => {
    const view = render(<PrbLoadBar utilization={1} shares={[{ label: "ue-001", value: 0.6, slot: 0 }, { label: "ue-002", value: 0.4, slot: 1 }]} />)
    expect(Array.from(screen.getByRole("meter").querySelectorAll("[data-share]")).map((share) => share.getAttribute("data-share"))).toEqual(["ue-001", "ue-002"])

    // Shares that together overrun the bar are scaled back to it, each keeping its share of the whole.
    view.rerender(<PrbLoadBar utilization={1} shares={[{ label: "ue-001", value: 0.8, slot: 0 }, { label: "ue-002", value: 0.4, slot: 1 }]} />)
    const shares = Array.from(screen.getByRole("meter").querySelectorAll("[data-share]"))
    const widths = shares.map((share) => Number(share.getAttribute("data-share-of-bar")))
    expect(widths[0]).toBeCloseTo(2 / 3, 12)
    expect(widths[1]).toBeCloseTo(1 / 3, 12)
  })

  it("colours each share with a colour the design system names, so that the stylesheet tool writes a rule for it", async () => {
    // A share's colour is chosen at run time from a list, and the stylesheet tool writes a rule only
    // for a colour it can see named: a list entry that names no colour of the design system would
    // draw a share with no colour at all, and nothing in a test browser would show it.
    const specifier = ["node", "fs"].join(":")
    const fs = (await import(specifier)) as { readFileSync(path: string, encoding: string): string }
    const designSystem = fs.readFileSync("src/index.css", "utf8")
    expect(SHARE_GROUNDS.length).toBeGreaterThanOrEqual(5)
    for (const ground of [...SHARE_GROUNDS, "bg-idle/25"]) {
      const colour = /^bg-([a-z-]+)(?:\/\d+)?$/.exec(ground)?.[1]
      expect(colour, ground).toBeDefined()
      expect(designSystem, ground).toContain(`--color-${colour ?? ""}:`)
    }
    // The palette's own order, as the charts take it: blue, teal, purple, orange.
    expect(SHARE_GROUNDS.slice(0, 4)).toEqual(["bg-blue", "bg-teal", "bg-purple", "bg-orange"])
  })

  it("writes nothing measured where neither a share nor the blocks in use are given", () => {
    render(<PrbLoadBar utilization={null} shares={[{ label: "ue-001", value: 0, slot: 0 }]} stacked />)
    expect(screen.getByRole("meter").getAttribute("aria-valuenow")).toBeNull()
    expect(screen.getByText("—")).toBeDefined()
  })
})

describe("the strip under the scene that reads the terminal on screen", () => {
  const meta = playbackMetaFixture({ stationCount: 3, terminalCount: 8 })
  const walker = meta.nodes.find((node) => node.node_id === "ue-002")
  if (walker === undefined) {
    throw new Error("the cast of the fixture has no ue-002")
  }

  it("names the terminal, the station serving it and whether a building stands between them", () => {
    // Terminal 5 is behind the second building from window 200, served by the second station.
    const sample = terminalSampleFixture(5, OCCLUSION.fromWindow + 1, 3)
    render(<TerminalLiveStrip node={meta.nodes.find((node) => node.node_id === sample.node_id) ?? null} sample={sample} />)
    const strip = screen.getByRole("region", { name: "终端实时读数" })
    expect(strip.textContent).toContain("ue-005")
    expect(strip.textContent).toContain("行人终端")
    expect(strip.textContent).toContain(sample.serving_node_id ?? "")
    expect(strip.textContent).toContain("遮挡")
  })

  it("reads what the terminal measured in the window on screen, each measure under its name", () => {
    const sample = { ...terminalSampleFixture(2, 3, 3), rsrp_dbm: -88.4, sinr_db: 12.26, effective_throughput_mbps: 1.5, queue_depth: 4, retransmissions: 1 }
    render(<TerminalLiveStrip node={walker} sample={sample} />)
    const strip = screen.getByRole("region", { name: "终端实时读数" })
    expect(strip.textContent).toContain("-88.4")
    expect(strip.textContent).toContain("dBm")
    expect(strip.textContent).toContain("12.3")
    expect(strip.textContent).toContain("dB")
    expect(strip.textContent).toContain("1.50")
    expect(strip.textContent).toContain("Mbit/s")
    expect(strip.textContent).toContain("4")
    expect(strip.textContent).toContain("排队")
    expect(strip.textContent).toContain("重传")
    expect(strip.textContent).not.toContain("遮挡")
  })

  it("reads nothing measured as a dash while the scene is the preview of its script, and says that nothing of the radio was computed", () => {
    render(<TerminalLiveStrip node={walker} sample={null} />)
    const strip = screen.getByRole("region", { name: "终端实时读数" })
    expect(strip.textContent).toContain(SCRIPT_PREVIEW_LABEL)
    expect(strip.textContent).toContain("ue-002")
    expect(strip.textContent).not.toMatch(/-?\d+(?:\.\d+)?\s*(?:dBm|dB|Mbit\/s)/)
    for (const name of ["RSRP", "SINR"]) {
      const measure = within(strip).getByText(name).closest("div,dd")
      expect(measure?.textContent).toContain("—")
    }
  })

  it("says how to choose a terminal where none is on screen, and reads no number", () => {
    render(<TerminalLiveStrip node={null} sample={null} />)
    const strip = screen.getByRole("region", { name: "终端实时读数" })
    expect(strip.textContent).toContain("点击")
    expect(strip.textContent).not.toContain("dBm")
  })

  it("is handed over to the terminal of the handover, where a person asks for the detail of its traffic", () => {
    const onDrillDown = vi.fn()
    const sample = { ...terminalSampleFixture(4, HANDOVER.windowIndex, 3) }
    render(<TerminalLiveStrip node={meta.nodes.find((node) => node.node_id === sample.node_id) ?? null} sample={sample} onDrillDown={onDrillDown} />)
    fireEvent.click(screen.getByRole("button", { name: /业务明细/ }))
    expect(onDrillDown).toHaveBeenCalledTimes(1)
  })
})
