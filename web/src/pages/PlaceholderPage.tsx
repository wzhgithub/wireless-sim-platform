import { Construction } from "lucide-react"
import type { ReactElement } from "react"
import { TextLink } from "../ui/kit"

/**
 * What a page shows while its stage has not replaced it: a centred card in the
 * way of the notice the gateway cannot be reached — an icon on a tinted tile,
 * the page's name, one sentence saying the page is not there yet, and the way
 * back — never an empty page.
 */
export function PlaceholderPage({ title }: { title: string }): ReactElement {
  return (
    <section className="flex min-w-0 flex-1 flex-col items-center justify-center px-2 py-12">
      <div className="flex w-full max-w-md flex-col items-center rounded-2xl border border-border bg-card p-9 text-center shadow-card">
        <span
          aria-hidden="true"
          className="flex size-12 items-center justify-center rounded-full bg-blue-500/10 text-blue-600 dark:text-blue-400 [&_svg]:size-6"
        >
          <Construction />
        </span>
        <h1 className="mt-5 text-xl leading-7 font-semibold tracking-tight text-foreground">{title}</h1>
        <p className="mt-2 text-sm leading-6 text-muted-foreground">此页面尚未实现。</p>
        <p className="mt-1 text-sm leading-6 text-muted-foreground">
          这个页面的功能还没有搬到新的界面上。您可以先返回首页使用其他页面。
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
