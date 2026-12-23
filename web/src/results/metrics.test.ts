import { describe, expect, it } from "vitest"
import {
  formatCount,
  formatDb,
  formatDbm,
  formatKnobValue,
  formatMetric,
  formatRatio,
  formatSeconds,
  formatUtcTime,
} from "./metrics"

describe("formatCount", () => {
  it("shows a whole number of packets with thousands grouped", () => {
    expect(formatCount(0)).toBe("0")
    expect(formatCount(941)).toBe("941")
    expect(formatCount(12345)).toBe("12,345")
    expect(formatCount(1234567)).toBe("1,234,567")
  })
})

describe("formatRatio", () => {
  it("shows a share as a percentage, dropping a trailing zero", () => {
    expect(formatRatio(0)).toBe("0%")
    expect(formatRatio(0.5)).toBe("50%")
    expect(formatRatio(0.9731)).toBe("97.3%")
    expect(formatRatio(1)).toBe("100%")
    expect(formatRatio(0.98765)).toBe("98.8%")
  })
})

describe("formatDb", () => {
  it("shows a SINR in dB with two decimals, trimming trailing zeros", () => {
    expect(formatDb(12.3456)).toBe("12.35 dB")
    expect(formatDb(-3)).toBe("-3 dB")
    expect(formatDb(0)).toBe("0 dB")
  })
  it("shows nothing measured as a dash", () => {
    expect(formatDb(null)).toBe("—")
  })
})

describe("formatDbm", () => {
  it("shows a power in dBm", () => {
    expect(formatDbm(-72.5)).toBe("-72.5 dBm")
    expect(formatDbm(-100.001)).toBe("-100 dBm")
    expect(formatDbm(null)).toBe("—")
  })
})

describe("formatSeconds", () => {
  it("shows a simulation time in seconds", () => {
    expect(formatSeconds(0)).toBe("0 s")
    expect(formatSeconds(12.3456)).toBe("12.35 s")
    expect(formatSeconds(90)).toBe("90 s")
  })
})

describe("formatUtcTime", () => {
  // The gateway writes every instant in UTC and the console shows it in the time zone of the
  // person reading it. Every test runs in the fixed zone of src/testing/setup.ts (Asia/Shanghai,
  // eight hours east of UTC), so the expected text is the same on every machine.
  it("shows an instant the gateway wrote in UTC in the reader's own time zone", () => {
    // 08:00 in UTC is 16:00 in the test's zone.
    expect(formatUtcTime("2026-12-01T08:00:00Z")).toBe("2026-12-01 16:00:00")
    expect(formatUtcTime("2026-12-23T14:05:09.123Z")).toBe("2026-12-23 22:05:09")
    // 20:00 in UTC is already the next morning in the test's zone.
    expect(formatUtcTime("2026-12-01T20:00:00Z")).toBe("2026-12-02 04:00:00")
  })

  it("shows a time written without a zone as it was written", () => {
    expect(formatUtcTime("2026-12-01T08:00:00")).toBe("2026-12-01 08:00:00")
  })

  it("leaves text it cannot read as it is", () => {
    expect(formatUtcTime("not a time")).toBe("not a time")
  })
})

describe("formatKnobValue", () => {
  it("shows the written value the way it was written", () => {
    expect(formatKnobValue(23)).toBe("23")
    expect(formatKnobValue(-1.5)).toBe("-1.5")
    expect(formatKnobValue("channel-a")).toBe("channel-a")
    expect(formatKnobValue(true)).toBe("true")
    expect(formatKnobValue(null)).toBe("null")
    expect(formatKnobValue([1, 2])).toBe("[1,2]")
    expect(formatKnobValue({ mode: "auto" })).toBe('{"mode":"auto"}')
  })
})

describe("formatMetric", () => {
  it("formats every metric kind the run and experiment pages show", () => {
    expect(formatMetric("count", 12345)).toBe("12,345")
    expect(formatMetric("ratio", 0.9731)).toBe("97.3%")
    expect(formatMetric("dbm", -72.5)).toBe("-72.5 dBm")
    expect(formatMetric("db", 12.3456)).toBe("12.35 dB")
    expect(formatMetric("seconds", 12.3456)).toBe("12.35 s")
    // Every test runs in the fixed zone of src/testing/setup.ts: 08:00 in UTC is 16:00 there.
    expect(formatMetric("utc_time", "2026-12-01T08:00:00Z")).toBe("2026-12-01 16:00:00")
    expect(formatMetric("text", "completed")).toBe("completed")
  })
  it("shows a dash for a value that is not there", () => {
    expect(formatMetric("count", null)).toBe("—")
    expect(formatMetric("ratio", null)).toBe("—")
    expect(formatMetric("db", null)).toBe("—")
    expect(formatMetric("text", null)).toBe("—")
  })
})
