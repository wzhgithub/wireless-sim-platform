import type { ReactElement } from "react"
import { useSession } from "../session/SessionContext"

/**
 * Renders the page only for an administrator; an ordinary user who opens it
 * anyway sees a plain notice instead of its content.
 */
export function RequireAdministrator({ children }: { children: ReactElement }): ReactElement {
  const { user } = useSession()
  if (user === null || !user.is_admin) {
    return (
      <section className="admin-only-notice">
        <h1>需要管理员权限</h1>
        <p>此页面只有管理员可以打开。</p>
      </section>
    )
  }
  return children
}
