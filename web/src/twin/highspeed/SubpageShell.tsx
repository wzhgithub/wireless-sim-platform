/**
 * The shell of a twin subpage (features 74 and 76): its heading, the way back to the workbench it
 * was opened from — carrying the workbench's context in the subpage's own address, so that nothing
 * is lost on the way (see `./subpageContext`) — the whole page taken to full screen, and the way to
 * print it or save it as a PDF.
 *
 * The printed page is a report: the controls, the filters and the way back are left out, each block
 * is kept whole on one sheet, and the tables are drawn with their rules. The rules that make it so
 * are the `@media print` rules of `pages/twin/subpages.css`, which name this shell's classes.
 */

import { useRef } from "react"
import type { ReactElement, ReactNode } from "react"
import { Link, useSearchParams } from "react-router-dom"
import { ArrowLeft, Maximize, Printer } from "lucide-react"
import { buttonVariants, PageHeader } from "../../ui/kit"
import { contextSummary, subpageReturnPath } from "./subpageContext"

export interface SubpageShellProps {
  /** The page's name, as its one heading of the first level. */
  readonly title: string
  /** One sentence on what the page is for. */
  readonly description?: string
  /** What the page offers to do beside its name: the words things are labelled with, say. */
  readonly extra?: ReactNode
  readonly children: ReactNode
}

/** Asks the browser for the whole screen for the page; where it cannot be given, the page stays as it is. */
function takeFullScreen(element: HTMLElement | null): void {
  const request = element?.requestFullscreen
  if (typeof request !== "function") {
    return
  }
  void request.call(element).catch(() => undefined)
}

/** A twin subpage: its heading, the way back with the workbench's context, full screen, and print. */
export function SubpageShell({ title, description, extra, children }: SubpageShellProps): ReactElement {
  const [searchParams] = useSearchParams()
  const returnTo = subpageReturnPath(searchParams)
  const root = useRef<HTMLDivElement | null>(null)
  return (
    <div ref={root} className="subpage">
      <header className="subpage-toolbar subpage-no-print">
        <PageHeader title={title} description={description} extra={extra} />
        <div className="flex shrink-0 flex-wrap items-center gap-2">
          {returnTo !== null && (
            <Link to={returnTo} className={buttonVariants({ variant: "outline", size: "sm" })}>
              <ArrowLeft aria-hidden="true" />
              返回工作台
            </Link>
          )}
          <ButtonLike onClick={() => takeFullScreen(root.current)}>
            <Maximize aria-hidden="true" />
            全屏
          </ButtonLike>
          <ButtonLike onClick={() => window.print()}>
            <Printer aria-hidden="true" />
            打印 / 存为 PDF
          </ButtonLike>
        </div>
      </header>
      {/* On paper the page names itself and says where its data comes from; on screen its heading already does. */}
      <header className="subpage-print-only subpage-report-header">
        <p className="subpage-report-title">{title}</p>
        {description !== undefined && <p>{description}</p>}
        <p className="subpage-report-context">{contextSummary(searchParams)}</p>
      </header>
      <main className="subpage-content">{children}</main>
    </div>
  )
}

/** A quiet button of the shell's toolbar. */
function ButtonLike({ onClick, children }: { readonly onClick: () => void; readonly children: ReactNode }): ReactElement {
  return (
    <button type="button" className={buttonVariants({ variant: "outline", size: "sm" })} onClick={onClick}>
      {children}
    </button>
  )
}
