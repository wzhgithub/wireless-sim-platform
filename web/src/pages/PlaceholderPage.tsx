import type { ReactElement } from "react"
import { PageHeader, Panel, TextLink } from "../ui/kit"

/**
 * What a page shows while its stage has not replaced it: the page's name and
 * one sentence saying the page is not there yet — never an empty page — and
 * the way back to the console's first page.
 */
export function PlaceholderPage({ title }: { title: string }): ReactElement {
  return (
    <section className="notice-page">
      <PageHeader title={title} description="此页面尚未实现。" />
      <Panel label="回到控制台">
        <p>这个页面的功能还没有搬到新的界面上。您可以先返回首页使用其他页面。</p>
        <div className="page-actions">
          <TextLink to="/">返回首页</TextLink>
        </div>
      </Panel>
    </section>
  )
}
