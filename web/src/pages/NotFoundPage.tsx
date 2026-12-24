import { SearchX } from "lucide-react"
import type { ReactElement } from "react"
import { TextLink } from "../ui/kit"

/**
 * What an unknown address inside the console shows: a centred card in the way
 * of the notice the gateway cannot be reached — an icon on a tinted tile, the
 * page's name, one sentence on what to do, and the way back — so the visitor
 * never meets a blank page.
 */
export function NotFoundPage(): ReactElement {
  return (
    <section className="flex min-w-0 flex-1 flex-col items-center justify-center px-2 py-12">
      <div className="flex w-full max-w-md flex-col items-center rounded-2xl border border-border bg-card p-9 text-center shadow-card">
        <span
          aria-hidden="true"
          className="flex size-12 items-center justify-center rounded-full bg-zinc-500/10 text-zinc-600 dark:text-zinc-400 [&_svg]:size-6"
        >
          <SearchX />
        </span>
        <h1 className="mt-5 text-xl leading-7 font-semibold tracking-tight text-foreground">页面不存在</h1>
        <p className="mt-2 text-sm leading-6 text-muted-foreground">您打开的地址在控制台中不存在。</p>
        <p className="mt-1 text-sm leading-6 text-muted-foreground">
          您可以从左侧的页面列表前往任何页面，或现在就返回首页。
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
