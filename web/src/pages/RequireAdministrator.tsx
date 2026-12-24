import { Lock } from "lucide-react"
import type { ReactElement } from "react"
import { TextLink } from "../ui/kit"
import { useSession } from "../session/SessionContext"

/**
 * Renders the page only for an administrator; an ordinary user who opens it
 * anyway sees a centred card in the way of the notice the gateway cannot be
 * reached — an icon on a tinted tile, the page's name, one sentence, and the
 * way back — instead of its content.
 */
export function RequireAdministrator({ children }: { children: ReactElement }): ReactElement {
  const { user } = useSession()
  if (user === null || !user.is_admin) {
    return (
      <section className="flex min-w-0 flex-1 flex-col items-center justify-center px-2 py-12">
        <div className="flex w-full max-w-md flex-col items-center rounded-2xl border border-border bg-card p-9 text-center shadow-card">
          <span
            aria-hidden="true"
            className="flex size-12 items-center justify-center rounded-full bg-amber-500/10 text-amber-600 dark:text-amber-400 [&_svg]:size-6"
          >
            <Lock />
          </span>
          <h1 className="mt-5 text-xl leading-7 font-semibold tracking-tight text-foreground">
            需要管理员权限
          </h1>
          <p className="mt-2 text-sm leading-6 text-muted-foreground">此页面只有管理员可以打开。</p>
          <p className="mt-1 text-sm leading-6 text-muted-foreground">
            您现在使用的账号不是管理员。请让管理员为您的账号开通权限，或返回首页使用其他页面。
          </p>
          <TextLink
            to="/"
            className="mt-6 inline-flex h-9 items-center justify-center rounded-md bg-primary px-4 text-sm font-medium text-primary-foreground shadow-xs hover:bg-primary/90 hover:no-underline"
          >
            返回首页
          </TextLink>
        </div>
      </section>
    )
  }
  return children
}
