import { fireEvent, render, screen, within } from "@testing-library/react"
import type { ComponentProps } from "react"
import { describe, expect, it, vi } from "vitest"
import { playbackFrameFixture, playbackMetaFixture } from "../api/twinFixtures"
import type { PlaybackFrameJson, PlaybackMetaJson } from "../api/types"
import { compactWindow } from "../playback/frameStore"
import type { WindowPoint } from "../playback/frameStore"
import type { PlaybackController } from "../playback/usePlaybackController"
import { SCRIPT_PREVIEW_LABEL } from "../shared/scriptPreviewMotion"
import { scenePolicyOf } from "../workspace/scenePolicy"
import { WALK_FIXED, WALK_PEDESTRIAN, WALK_STATION, walkBundleFixture } from "../workspace/workspaceFixtures"
import { MonitorDock } from "./MonitorDock"

/**
 * The monitor of the scene, the right-hand column of the workspace: what it shows is read from
 * what the scene and the run on screen have — never from which place the scene was made in. While
 * no run is on screen it shows no number of the radio; once one is, every number is the run's own.
 */

/** A run with one station and the two terminals of the walking campus. */
const SHAPE = { stationCount: 1, terminalCount: 2, durationS: 20 } as const
const meta: PlaybackMetaJson = { ...playbackMetaFixture(SHAPE), run_id: "run-1" }
/** The cast of the walking campus's script, as its scene lists it: a station, a pedestrian and a fixed terminal. */
const cast: PlaybackMetaJson = {
  ...meta,
  nodes: [
    { node_id: WALK_STATION, role: "gateway", terminal_type: "base_station", position_m: [0, 15, 0], serving_node_id: null },
    { node_id: WALK_PEDESTRIAN, role: "terminal", terminal_type: "pedestrian", position_m: [-40, -80, 1.5], serving_node_id: WALK_STATION },
    { node_id: WALK_FIXED, role: "terminal", terminal_type: "fixed", position_m: [-48, 1.5, 45], serving_node_id: WALK_STATION },
  ],
}

/** A playback as the page hands one to the dock: what it shows of a run whose windows are on screen. */
function playbackOf(frames: readonly PlaybackFrameJson[], points: readonly WindowPoint[] = frames.map((frame) => compactWindow(frame, meta))): PlaybackController {
  const frame = frames.at(-1) ?? null
  return {
    status: "ready",
    error: null,
    meta,
    frame,
    frameIndex: frame?.window_index ?? 0,
    simTimeS: frame?.start_s ?? 0,
    playing: true,
    buffering: false,
    ended: false,
    speed: 1,
    loop: true,
    selectedNodeId: null,
    detail: null,
    detailLoading: false,
    slotIndex: 0,
    durationS: meta.duration_s,
    windowS: meta.window_ms / 1000,
    slotTimeS: 0,
    slotsPerWindow: 100,
    seriesRevision: points.length,
    series: () => points,
    seek: () => undefined,
  } as unknown as PlaybackController
}

/** The monitor drawn as a page draws it. */
function renderDock(props: Partial<ComponentProps<typeof MonitorDock>> = {}): ReturnType<typeof render> {
  return render(
    <MonitorDock
      playback={null}
      cast={cast.nodes}
      preview
      selectedNodeId={null}
      onSelect={() => undefined}
      onLocate={() => undefined}
      policy={null}
      {...props}
    />,
  )
}

/** What the two rate cards read, by their names. */
const rateOf = (name: string): string => {
  const card = screen.getByText(name).closest(".twin-monitor-rate")
  if (card === null) {
    throw new Error(`no rate card named ${name}`)
  }
  return card.querySelector(".value")?.textContent ?? ""
}

/** Whether a number of the radio is written anywhere in the dock: a power, a quality, a rate or a share. */
const RADIO_NUMBER = /-?\d+(?:\.\d+)?\s*(?:dBm|dB|Mbit\/s|%)|PRB\s*\d+/

describe("the monitor while the scene is the preview of its script", () => {
  it("says the scene is a preview and that nothing of the radio was computed, and writes no number of the radio anywhere", () => {
    const { container } = renderDock({ policy: scenePolicyOf(walkBundleFixture({ scheduler: "rr" })) })

    const dock = screen.getByRole("region", { name: "监测" })
    expect(within(dock).getAllByText(SCRIPT_PREVIEW_LABEL).length).toBeGreaterThan(0)
    expect(rateOf("上行吞吐量")).toBe("—")
    expect(rateOf("下行吞吐量")).toBe("—")
    // Not in a card, a row, a bar or a tag: the preview computes nothing.
    expect(container.textContent ?? "").not.toMatch(RADIO_NUMBER)
    for (const absent of ["RSRP", "SINR", "平均"]) {
      expect(container.textContent ?? "", absent).not.toContain(absent)
    }
  })

  it("says only a dash, and never that the scene is a preview, where the page shows a run whose first window is not on screen yet", () => {
    renderDock({ preview: false, waiting: "正在读取这次运行…" })
    expect(rateOf("上行吞吐量")).toBe("—")
    expect(rateOf("下行吞吐量")).toBe("—")
    expect(screen.queryByText(SCRIPT_PREVIEW_LABEL)).toBeNull()
    expect(screen.getByText("正在读取这次运行…")).toBeDefined()
  })

  it("names the station the script sets out, and the terminals it serves, without a number of the radio", () => {
    renderDock()
    const dock = screen.getByRole("region", { name: "监测" })
    expect(within(dock).getByText("基站运行状态")).toBeDefined()
    // The station's pill counts the terminals the script links to it.
    expect(dock.querySelector(".twin-monitor-station")?.textContent).toContain(WALK_STATION)
    expect(dock.querySelector(".twin-monitor-station")?.textContent).toContain("2")
  })

  it("draws no chart and no bar of blocks while no window of a run is on screen, where the scene has no order to schedule by", () => {
    renderDock()
    expect(screen.queryAllByRole("img")).toHaveLength(0)
    expect(screen.queryAllByRole("meter")).toHaveLength(0)
    expect(screen.queryByText("PRB 分配")).toBeNull()
    expect(screen.queryByText("调度策略")).toBeNull()
  })

  it("shows the way the blocks are divided only where the scene's stations schedule them, with nothing measured", () => {
    renderDock({ policy: scenePolicyOf(walkBundleFixture({ scheduler: "rr" })) })
    expect(screen.getByText("PRB 分配")).toBeDefined()
    const meters = screen.getAllByRole("meter")
    expect(meters).toHaveLength(1)
    expect(meters[0]?.getAttribute("aria-valuenow")).toBeNull()
    expect(meters[0]?.getAttribute("aria-valuetext")).toBe("—")
  })

  it("lists the terminals the script sets out, each with nothing measured, and the way to choose one", () => {
    const onSelect = vi.fn()
    renderDock({ onSelect })
    const list = screen.getByRole("list", { name: "监测的终端" })
    const rows = within(list).getAllByRole("listitem")
    expect(rows).toHaveLength(2)
    for (const row of rows) {
      expect(row.textContent).toContain("—")
      expect(row.textContent).not.toMatch(RADIO_NUMBER)
    }
    expect(within(list).getByText(WALK_PEDESTRIAN)).toBeDefined()
    expect(within(list).getByText(WALK_FIXED)).toBeDefined()
    fireEvent.click(within(screen.getByRole("list", { name: "监测的终端" })).getByText(WALK_FIXED))
    expect(onSelect).toHaveBeenCalledWith(WALK_FIXED)
  })

  it("offers the way to follow a terminal that moves, and not one that stands still", () => {
    const onFollow = vi.fn()
    renderDock({ onFollow })
    const list = screen.getByRole("list", { name: "监测的终端" })
    fireEvent.click(within(list).getByRole("button", { name: `跟随 ${WALK_PEDESTRIAN}` }))
    expect(onFollow).toHaveBeenCalledWith(WALK_PEDESTRIAN)
    expect(within(list).queryByRole("button", { name: `跟随 ${WALK_FIXED}` })).toBeNull()
  })

  it("says what is becoming of the run the engine is making of the scene, where the page has something to say of it", () => {
    renderDock({ waiting: <p>正在由引擎计算这个场景的默认运行…</p> })
    expect(screen.getByText("正在由引擎计算这个场景的默认运行…")).toBeDefined()
  })
})

describe("the monitor once a run of the scene is on screen", () => {
  const frame = playbackFrameFixture(0, SHAPE)

  it("leads with the two rates the station carried in the window on screen, as the engine measured them", () => {
    renderDock({ playback: playbackOf([frame]), cast: meta.nodes })
    const station = frame.stations[0]
    expect(station).toBeDefined()
    expect(rateOf("上行吞吐量")).toBe(`${station?.uplink_throughput_mbps.toFixed(2)} Mbit/s`)
    expect(rateOf("下行吞吐量")).toBe(`${station?.downlink_throughput_mbps.toFixed(2)} Mbit/s`)
    expect(rateOf("上行吞吐量")).toBe("3.25 Mbit/s")
    expect(rateOf("下行吞吐量")).toBe("12.50 Mbit/s")
    // Nothing says the scene is a preview any longer.
    expect(screen.queryByText(SCRIPT_PREVIEW_LABEL)).toBeNull()
  })

  it("reads the station chosen alone where a person has chosen one, and all the stations together otherwise", () => {
    const two = { ...SHAPE, stationCount: 2 }
    const wide = playbackFrameFixture(0, two)
    renderDock({ playback: playbackOf([wide]), cast: playbackMetaFixture(two).nodes, selectedNodeId: "gnb-02", policy: null })
    expect(rateOf("上行吞吐量")).toBe(`${wide.stations[1]?.uplink_throughput_mbps.toFixed(2)} Mbit/s`)
  })

  it("draws the curves of the run with its events marked, and takes the playhead to a moment a person chooses", () => {
    const seek = vi.fn()
    // The windows from 9.5 s to 12.4 s of the run, around the handover its timeline marks at 10 s.
    const points = Array.from({ length: 30 }, (_, index) => compactWindow(playbackFrameFixture(95 + index, SHAPE), meta))
    const playback = playbackOf([playbackFrameFixture(124, SHAPE)], points)
    playback.seek = seek
    renderDock({ playback, cast: meta.nodes })

    const chart = screen.getByRole("img", { name: "全网平均 SINR" })
    expect(chart.querySelector("[data-series]")).not.toBeNull()
    // Drawn as a dock draws it: the curve alone, one to a line, without the table of its values.
    expect(chart.closest("figure")?.querySelector("table")).toBeNull()
    fireEvent.click(screen.getByRole("button", { name: /跳到/ }))
    expect(seek).toHaveBeenCalledTimes(1)
  })

  it("divides each station's blocks among the terminals it served in the window, and leaves the rest idle", () => {
    renderDock({ playback: playbackOf([frame]), cast: meta.nodes })
    expect(screen.getByText("PRB 分配")).toBeDefined()
    const meters = screen.getAllByRole("meter")
    expect(meters).toHaveLength(1)
    const station = frame.stations[0]
    expect(meters[0]?.getAttribute("aria-valuenow")).toBe(String(Math.round((station?.prb_utilization ?? 0) * 100)))
    // One share for each terminal that was given blocks, and the share left idle.
    const segments = Array.from(meters[0]?.querySelectorAll("[data-share]") ?? []).map((segment) => segment.getAttribute("data-share"))
    expect(segments).toEqual(["ue-001", "ue-002", "空闲"])
    // Each terminal's share is its share of the blocks the station used; the rest of the bar is idle.
    const used = frame.terminals.reduce((sum, terminal) => sum + terminal.prb_used, 0)
    const widths = Array.from(meters[0]?.querySelectorAll("[data-share]") ?? []).map((segment) => Number(segment.getAttribute("data-share-of-bar")))
    expect(widths[0]).toBeCloseTo((station?.prb_utilization ?? 0) * ((frame.terminals[0]?.prb_used ?? 0) / used), 6)
    expect(widths[2]).toBeCloseTo(1 - (station?.prb_utilization ?? 0), 6)
  })

  it("lists each terminal with the rate it carried and the blocks it was given, as the engine measured them", () => {
    renderDock({ playback: playbackOf([frame]), cast: meta.nodes })
    const terminal = frame.terminals[1]
    expect(terminal).toBeDefined()
    const row = within(screen.getByRole("list", { name: "监测的终端" })).getByText("ue-002").closest('[role="listitem"]')
    expect(row?.textContent).toContain(`${terminal?.effective_throughput_mbps.toFixed(2)} Mbit/s`)
    expect(row?.textContent).toContain(`${String(terminal?.prb_used)} 块`)
  })
})

describe("the scheduling policy of the scene", () => {
  const policy = scenePolicyOf(walkBundleFixture({ scheduler: "rr" }))
  if (policy === null) {
    throw new Error("the walking campus on the granted uplink advertises no policy")
  }

  it("is offered where the scene's stations schedule by a named order, with the scene's own order chosen", () => {
    const onPolicy = vi.fn()
    renderDock({ policy, onPolicy })
    const group = screen.getByRole("group", { name: "调度策略" })
    expect((within(group).getByRole("radio", { name: "RR 等权轮询" }) as HTMLInputElement).checked).toBe(true)
    expect((within(group).getByRole("radio", { name: "PF 比例公平" }) as HTMLInputElement).checked).toBe(false)

    fireEvent.click(within(group).getByRole("radio", { name: "PF 比例公平" }))
    expect(onPolicy).toHaveBeenCalledWith("pf")
  })

  it("is offered for no scene whose stations take fixed turns", () => {
    renderDock({ policy: scenePolicyOf(walkBundleFixture({ scheduler: null })) })
    expect(screen.queryByRole("group", { name: "调度策略" })).toBeNull()
  })

  it("is not changed while another run of the scene is being computed", () => {
    const onPolicy = vi.fn()
    renderDock({ policy, onPolicy, computing: true })
    const choice = screen.getByRole("radio", { name: "PF 比例公平" }) as HTMLInputElement
    expect(choice.disabled).toBe(true)
  })
})
