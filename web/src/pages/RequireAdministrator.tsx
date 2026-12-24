import type { ReactElement } from "react"
import { PageHeader, Panel, TextLink } from "../ui/kit"
import { useSession } from "../session/SessionContext"

/**
 * Renders the page only for an administrator; an ordinary user who opens it
 * anyway sees a plain notice instead of its content, and the way back to the
 * console's first page.
 */
export function RequireAdministrator({ children }: { children: ReactElement }): ReactElement {
  const { user } = useSession()
  if (user === null || !user.is_admin) {
    return (
      <section className="notice-page">
        <PageHeader title="需要管理员权限" description="此页面只有管理员可以打开。" />
        <Panel label="回到控制台">
          <p>您现在使用的账号不是管理员。请让管理员为您的账号开通权限，或返回首页使用其他页面。</p>
          <div className="page-actions">
            <TextLink to="/">返回首页</TextLink>
          </div>
        </Panel>
      </section>
    )
  }
  return children
}
