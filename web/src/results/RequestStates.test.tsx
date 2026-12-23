import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it, vi } from "vitest"
import { GatewayError, GatewayUnreachableError, NotSignedInError } from "../api/gatewayClient"
import { EmptyNotice, ErrorNotice, LoadingNotice, errorMessageOf } from "./RequestStates"

describe("errorMessageOf", () => {
  it("maps a gateway that cannot be reached to one sentence", () => {
    expect(errorMessageOf(new GatewayUnreachableError())).toBe("无法连接网关，请检查网络后重试。")
  })

  it("maps a refusal that needs an administrator to one sentence", () => {
    expect(errorMessageOf(new GatewayError(403, "FORBIDDEN", "administrator only"))).toBe(
      "此操作需要管理员权限。",
    )
  })

  it("maps a not-found refusal to the page's own sentence when it gives one", () => {
    const notFound = new GatewayError(404, "RESOURCE_NOT_FOUND", "run is not registered")
    expect(errorMessageOf(notFound, "未找到该运行。")).toBe("未找到该运行。")
    expect(errorMessageOf(notFound)).toBe("网关中没有这条记录。")
  })

  it("maps other refusals to a sentence of its own", () => {
    expect(errorMessageOf(new GatewayError(409, "ARTIFACT_INTEGRITY_ERROR", "damaged"))).toBe(
      "网关拒绝了这次请求。",
    )
  })

  it("maps a lost sign-in to a sentence of its own", () => {
    expect(errorMessageOf(new NotSignedInError(401, "UNAUTHENTICATED", "nobody"))).toBe(
      "登录状态已失效，请重新登录。",
    )
  })

  it("maps a failure it cannot name to a sentence of its own", () => {
    expect(errorMessageOf(new TypeError("boom"))).toBe("页面出了问题，请重试。")
  })
})

describe("the error notice", () => {
  it("reports the refusal in text", () => {
    render(<ErrorNotice error={new GatewayError(403, "FORBIDDEN", "administrator only")} />)
    expect(screen.getByRole("status").textContent).toBe("此操作需要管理员权限。")
  })

  it("adds the gateway's own message as a detail", () => {
    const { container } = render(
      <ErrorNotice error={new GatewayError(409, "ARTIFACT_INTEGRITY_ERROR", "the file is damaged")} />,
    )
    expect(screen.getByRole("status").textContent).toBe("网关拒绝了这次请求。")
    // The gateway's text is detail, beside the headline, not instead of it.
    expect(container.textContent).toContain("网关返回：the file is damaged")
  })

  it("offers to try again, and the retry reaches the page", async () => {
    const user = userEvent.setup()
    const onRetry = vi.fn()
    render(<ErrorNotice error={new GatewayError(500, "INTERNAL", "the gateway broke")} onRetry={onRetry} />)
    expect(screen.getByRole("status").textContent).toBe("网关拒绝了这次请求。")

    await user.click(screen.getByRole("button", { name: "重试" }))
    expect(onRetry).toHaveBeenCalledTimes(1)
  })

  it("renders nothing of its own when the gateway cannot be reached: the layout's notice is the way back", () => {
    // The layout replaces the page with its unreachable notice while the
    // network is dead, and that notice is the console's only role="alert";
    // a page never adds one of its own for this case.
    const { container } = render(<ErrorNotice error={new GatewayUnreachableError()} onRetry={() => undefined} />)
    expect(container.querySelector("p")).toBeNull()
    expect(screen.queryByRole("alert")).toBeNull()
    expect(screen.queryByRole("status")).toBeNull()
    expect(screen.queryByRole("button", { name: "重试" })).toBeNull()
  })
})

describe("the loading and empty notices", () => {
  it("says what is on its way", () => {
    render(<LoadingNotice label="正在加载作业…" />)
    expect(screen.getByRole("status").textContent).toBe("正在加载作业…")
  })

  it("says when there is nothing to show, and what to do instead", () => {
    render(<EmptyNotice title="还没有作业" hint="提交一个场景后，作业会出现在这里。" />)
    expect(screen.getByRole("heading", { name: "还没有作业" })).toBeDefined()
    expect(screen.getByText("提交一个场景后，作业会出现在这里。")).toBeDefined()
  })

  it("says there is nothing to show even without a hint", () => {
    render(<EmptyNotice title="没有 SINR 记录" />)
    expect(screen.getByRole("heading", { name: "没有 SINR 记录" })).toBeDefined()
  })
})
