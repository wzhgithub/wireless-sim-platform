import { Unplug } from "lucide-react"
import type { ReactElement } from "react"
import { Button } from "../ui/kit"

/**
 * What every page shows while the gateway cannot be reached: one notice that
 * says so, and the way back in — never an empty page that looks as if nothing
 * had happened.
 */
export function GatewayUnreachable({ onRetry }: { onRetry: () => void }): ReactElement {
  return (
    <main className="flex min-h-svh items-center justify-center bg-background px-6">
      <section className="flex w-full max-w-md flex-col items-center rounded-2xl border border-border bg-card p-9 text-center shadow-card">
        <span
          aria-hidden="true"
          className="flex size-12 items-center justify-center rounded-full bg-amber-500/10 text-amber-600 dark:text-amber-400 [&_svg]:size-6"
        >
          <Unplug />
        </span>
        <h1 className="mt-5 text-xl leading-7 font-semibold tracking-tight text-foreground">网关无法访问</h1>
        <p role="alert" className="mt-2 text-sm leading-6 text-muted-foreground">
          无法连接网关，请检查网络后重试。
        </p>
        <p className="mt-1 text-xs leading-5 text-muted-foreground">
          控制台通过网关提交仿真、读取结果；网关恢复后即可继续使用。
        </p>
        <Button className="mt-6" onClick={onRetry}>
          重试
        </Button>
      </section>
    </main>
  )
}
