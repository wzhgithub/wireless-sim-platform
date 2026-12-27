import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it } from "vitest"
import { MemoryRouter, Route, Routes } from "react-router-dom"
import type { ReactElement } from "react"
import { FakeGateway, fakeUser } from "../../testing/fakeGateway"
import { SessionProvider } from "../../session/SessionContext"
import { ConsoleLayout } from "../../layout/ConsoleLayout"
import { SignInPage } from "../SignInPage"
import { HostPage } from "./HostPage"

/** What GET /api/v1/host/status answers, as the interface notes describe it. */
const HOST_STATUS = {
  host_arch: "linux/amd64",
  gpu_model: "NVIDIA GeForce RTX 5090",
  jobs_pending: 2,
  jobs_running: 1,
  max_job_workers: 4,
  gpu_worker_slots: 2,
  gpu_slots_in_use: 1,
}

function serveHostStatus(gateway: FakeGateway, status: unknown = HOST_STATUS): void {
  gateway.answer("GET", "/api/v1/host/status", () => ({ status: 200, body: status }))
}

/** Renders the page the way the console does: inside the layout, signed in. */
function renderHostPage(gateway: FakeGateway, element: ReactElement = <HostPage />): void {
  render(
    <MemoryRouter initialEntries={["/host"]}>
      <SessionProvider fetch={gateway.fetch}>
        <Routes>
          <Route path="/login" element={<SignInPage />} />
          <Route element={<ConsoleLayout />}>
            <Route path="/host" element={element} />
          </Route>
        </Routes>
      </SessionProvider>
    </MemoryRouter>,
  )
}

/** The value the page shows under one stat's name. */
function statValue(label: string): string {
  const term = screen.getByText(label)
  const description = term.nextElementSibling
  expect(description?.tagName).toBe("DD")
  return description?.textContent ?? ""
}

describe("the host page", () => {
  it("shows every number the gateway answers", async () => {
    const gateway = new FakeGateway(fakeUser())
    serveHostStatus(gateway)
    renderHostPage(gateway)

    await waitFor(() => expect(statValue("排队中的作业")).toBe("2"))
    expect(statValue("正在运行的作业")).toBe("1")
    expect(statValue("同时执行的作业数上限")).toBe("4")
    expect(statValue("GPU 推理槽位")).toBe("在用 1／共 2")
    expect(statValue("主机架构")).toBe("linux/amd64")
    expect(statValue("GPU 型号")).toBe("NVIDIA GeForce RTX 5090")
  })

  it("says 未知 for what the gateway cannot name or count", async () => {
    const gateway = new FakeGateway(fakeUser())
    serveHostStatus(gateway, { ...HOST_STATUS, gpu_model: null, gpu_slots_in_use: null })
    renderHostPage(gateway)

    await waitFor(() => expect(statValue("GPU 型号")).toBe("未知"))
    expect(statValue("GPU 推理槽位")).toBe("在用 未知／共 2")
  })

  it("says plainly that the accelerator's own utilisation is not measured", async () => {
    const gateway = new FakeGateway(fakeUser())
    serveHostStatus(gateway)
    renderHostPage(gateway)

    await waitFor(() => expect(statValue("排队中的作业")).toBe("2"))
    expect(screen.getByText("平台不测量加速器本身的利用率与显存占用，因此这里不显示这些信息。")).toBeDefined()
    // No stat the platform does not measure: the page's numbers are only the ones the gateway keeps.
    const labels = Array.from(document.querySelectorAll(".host-stats dt")).map((term) => term.textContent)
    expect(labels).toEqual([
      "主机架构",
      "GPU 型号",
      "排队中的作业",
      "正在运行的作业",
      "同时执行的作业数上限",
      "GPU 推理槽位",
    ])
  })

  it("sets its three short blocks side by side, inside one card", async () => {
    const gateway = new FakeGateway(fakeUser())
    serveHostStatus(gateway)
    renderHostPage(gateway)

    await waitFor(() => expect(statValue("排队中的作业")).toBe("2"))
    // One card holds what the host is, what it is doing and what it allows at once: three short
    // blocks do not ask for three cards.
    const cardOf = (label: string): Element | null => screen.getByText(label).closest("section")!.closest(".shadow-card")
    const card = cardOf("主机架构")
    expect(card).not.toBeNull()
    expect(cardOf("排队中的作业")).toBe(card)
    expect(cardOf("同时执行的作业数上限")).toBe(card)
  })

  it("says it is loading before the first answer arrives", async () => {
    const gateway = new FakeGateway(fakeUser())
    serveHostStatus(gateway)
    gateway.latencyMs = 200
    renderHostPage(gateway)

    // The session resolves first; the page's own request is the second wait.
    expect(await screen.findByText("正在加载主机状态…")).toBeDefined()
    await waitFor(() => expect(statValue("排队中的作业")).toBe("2"))
    expect(screen.queryByText("正在加载主机状态…")).toBeNull()
  })

  it("refreshes the numbers every few seconds", async () => {
    const user = userEvent.setup()
    const gateway = new FakeGateway(fakeUser())
    serveHostStatus(gateway)
    renderHostPage(gateway, <HostPage refreshIntervalMs={10} />)
    await waitFor(() => expect(statValue("正在运行的作业")).toBe("1"))

    serveHostStatus(gateway, { ...HOST_STATUS, jobs_running: 5, jobs_pending: 7 })

    await waitFor(() => expect(statValue("正在运行的作业")).toBe("5"))
    expect(statValue("排队中的作业")).toBe("7")
    const polls = gateway.requests.filter((request) => request.path === "/api/v1/host/status")
    expect(polls.length).toBeGreaterThanOrEqual(2)
    expect(user).toBeDefined()
  })

  it("reports a refused request and recovers through 重试", async () => {
    const user = userEvent.setup()
    const gateway = new FakeGateway(fakeUser())
    gateway.answer("GET", "/api/v1/host/status", () => ({
      status: 500,
      body: { error_code: "INTERNAL", message: "the gateway broke", details: {} },
    }))
    renderHostPage(gateway)

    const alert = await screen.findByRole("alert")
    expect(alert.textContent).toContain("主机状态加载失败。")
    expect(screen.getByRole("button", { name: "重试" })).toBeDefined()

    serveHostStatus(gateway)
    await user.click(screen.getByRole("button", { name: "重试" }))

    await waitFor(() => expect(statValue("排队中的作业")).toBe("2"))
    expect(screen.queryByRole("alert")).toBeNull()
  })

  it("adds the gateway's own text as detail under its own Chinese sentence", async () => {
    const gateway = new FakeGateway(fakeUser())
    gateway.answer("GET", "/api/v1/host/status", () => ({
      status: 500,
      body: { error_code: "INTERNAL", message: "the store is locked", details: {} },
    }))
    renderHostPage(gateway)

    const alert = await screen.findByRole("alert")
    expect(alert.textContent).toContain("主机状态加载失败。")
    expect(alert.textContent).toContain("the store is locked")
  })

  it("when the gateway cannot be reached, the console says so and offers to try again", async () => {
    const gateway = new FakeGateway(fakeUser())
    serveHostStatus(gateway)
    renderHostPage(gateway, <HostPage refreshIntervalMs={10} />)
    await waitFor(() => expect(statValue("排队中的作业")).toBe("2"))

    gateway.goDown()

    const alert = await screen.findByRole("alert")
    expect(alert.textContent).toBe("无法连接网关，请检查网络后重试。")
    expect(screen.getByRole("button", { name: "重试" })).toBeDefined()
  })
})
