import { render, screen } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { StatusPill } from "./StatusPill"

describe("a status pill", () => {
  it.each([
    ["pending", "排队中"],
    ["running", "运行中"],
    ["succeeded", "已完成"],
    ["failed", "失败"],
    ["cancelled", "已取消"],
    ["created", "已创建"],
    ["validating", "校验中"],
    ["validation_failed", "校验失败"],
    ["building_scenario", "编译中"],
    ["build_failed", "编译失败"],
    ["ready", "就绪"],
    ["finalizing", "收尾中"],
    ["timeout", "超时"],
    ["run_failed", "运行失败"],
    ["artifact_failed", "归档失败"],
  ] as const)('reads the state "%s" as its word in Chinese', (status, word) => {
    render(<StatusPill status={status} />)

    expect(screen.getByText(word)).toBeDefined()
  })

  it("reads a state it does not know as the gateway wrote it, rather than showing nothing", () => {
    render(<StatusPill status="paused_by_operator" />)

    expect(screen.getByText("paused_by_operator")).toBeDefined()
  })
})
