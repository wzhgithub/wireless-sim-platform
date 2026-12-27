import type { ReactElement } from "react"
import { useSession } from "../../session/SessionContext"
import { PageHeader } from "../../ui/kit"
import { UserTokens } from "./UserTokens"
import "./users.css"

/**
 * The 访问令牌 page, open to every signed-in user: the one place an ordinary
 * user manages their own access tokens for the command line (the 用户 page,
 * being an administrator's, would never show it). It manages the signed-in
 * user's own tokens alone — nobody else's, whatever role they hold.
 *
 * The page leads with the list of the user's tokens; the offer that creates one
 * stands beside it on a wide window, and under it on a narrow one.
 */
export function AccessTokensPage(): ReactElement {
  const { user } = useSession()
  if (user === null) {
    // The layout never opens a page without a signed-in user; if it ever did, say so.
    return (
      <section className="access-tokens-page flex flex-col gap-6">
        <PageHeader title="访问令牌" />
        <p role="status">正在获取当前用户…</p>
      </section>
    )
  }
  return (
    <section className="access-tokens-page flex flex-col gap-6">
      <PageHeader
        title="访问令牌"
        description={`这里管理你自己（${user.username}）的访问令牌。命令行通过环境变量 WSIM_GATEWAY_TOKEN 提供令牌；命令行提交的作业归你所有，在网页上也能看到。`}
      />
      <UserTokens key={user.user_id} userId={user.user_id} beside />
    </section>
  )
}
