import type { ReactElement } from "react"
import { PageHeader, Panel, TextLink } from "../ui/kit"

/**
 * What an unknown address inside the console shows: the notice and the way
 * back — its own heading, a panel that says what to do, and the link home.
 */
export function NotFoundPage(): ReactElement {
  return (
    <section className="notice-page">
      <PageHeader title="页面不存在" description="您打开的地址在控制台中不存在。" />
      <Panel label="回到控制台">
        <p>您可以从左侧的页面列表前往任何页面，或现在就返回首页。</p>
        <div className="page-actions">
          <TextLink to="/">返回首页</TextLink>
        </div>
      </Panel>
    </section>
  )
}
