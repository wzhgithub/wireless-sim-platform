import type { ReactElement } from "react"
import { Button } from "../ui/kit"

/**
 * What every page shows while the gateway cannot be reached: one notice that
 * says so, and the way back in — never an empty page that looks as if nothing
 * had happened.
 */
export function GatewayUnreachable({ onRetry }: { onRetry: () => void }): ReactElement {
  return (
    <main className="gateway-unreachable">
      <h1>网关无法访问</h1>
      <p role="alert">无法连接网关，请检查网络后重试。</p>
      <p className="notice-hint">控制台通过网关提交仿真、读取结果；网关恢复后即可继续使用。</p>
      <Button type="primary" onClick={onRetry}>
        重试
      </Button>
    </main>
  )
}
