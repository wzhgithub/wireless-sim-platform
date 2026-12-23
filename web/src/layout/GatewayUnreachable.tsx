import type { ReactElement } from "react"

/**
 * What every page shows while the gateway cannot be reached: one notice that
 * says so, and the way back in — never an empty page that looks as if nothing
 * had happened.
 */
export function GatewayUnreachable({ onRetry }: { onRetry: () => void }): ReactElement {
  return (
    <main className="gateway-unreachable">
      <p role="alert">无法连接网关，请检查网络后重试。</p>
      <button type="button" onClick={onRetry}>
        重试
      </button>
    </main>
  )
}
