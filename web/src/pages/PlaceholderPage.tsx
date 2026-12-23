import type { ReactElement } from "react"

/**
 * What a page shows while its stage has not replaced it: the page's name and
 * one sentence saying the page is not there yet — never an empty page.
 */
export function PlaceholderPage({ title }: { title: string }): ReactElement {
  return (
    <section className="placeholder">
      <h1>{title}</h1>
      <p>此页面尚未实现。</p>
    </section>
  )
}
