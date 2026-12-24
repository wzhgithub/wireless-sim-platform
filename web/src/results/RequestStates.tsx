/**
 * What a page shows while it waits, when there is nothing to show, and when the gateway refuses —
 * the three states every page of the console keeps (never an empty area, an error always in text
 * and with a way to try again).
 *
 * One rule comes from the console's shell: when a request fails because the gateway cannot be
 * reached, a page renders nothing of its own for that case. The layout replaces the page with its
 * unreachable notice while the network is dead, and that notice — with the pages' own alerts —
 * is assertive; so {@link ErrorNotice} renders nothing for a
 * {@link GatewayUnreachableError}. For a refusal (a 404, a 403, a validation error, any error the
 * page can name) the notice renders the page's own sentence as a polite live region
 * (`role="status"`), so it is announced and read without adding an alert to a page that may have
 * its own.
 *
 * {@link errorMessageOf} maps one typed gateway error to one Chinese sentence of the console's own;
 * the gateway's English text may appear beside it as detail. {@link ErrorNotice} renders the
 * sentence (and the retry), {@link LoadingNotice} says what is on its way, and {@link EmptyNotice}
 * says there is nothing to show.
 */

import type { ReactElement } from "react"
import { cn } from "../lib/utils"
import { GatewayError, GatewayUnreachableError, NotSignedInError } from "../api/gatewayClient"
import { Button, EmptyState, NoticeFrame, Spinner } from "../ui/kit"
import { politeNoticeClasses } from "../ui/notice"
import type { ReactNode } from "react"
import "./results.css"

const UNREACHABLE_MESSAGE = "无法连接网关，请检查网络后重试。"
const ADMINISTRATOR_MESSAGE = "此操作需要管理员权限。"
const NOT_FOUND_MESSAGE = "网关中没有这条记录。"
const REFUSED_MESSAGE = "网关拒绝了这次请求。"
const NOT_SIGNED_IN_MESSAGE = "登录状态已失效，请重新登录。"
const UNKNOWN_MESSAGE = "页面出了问题，请重试。"

/** One Chinese sentence of the console's own for whatever a request met. */
export function errorMessageOf(error: unknown, notFoundMessage?: string): string {
  if (error instanceof GatewayUnreachableError) {
    return UNREACHABLE_MESSAGE
  }
  if (error instanceof NotSignedInError) {
    return NOT_SIGNED_IN_MESSAGE
  }
  if (error instanceof GatewayError) {
    if (error.status === 403) {
      return ADMINISTRATOR_MESSAGE
    }
    if (error.status === 404) {
      return notFoundMessage ?? NOT_FOUND_MESSAGE
    }
    return REFUSED_MESSAGE
  }
  return UNKNOWN_MESSAGE
}

/** The gateway's own message, when the error carried one — detail, never the headline. */
function gatewayDetailOf(error: unknown): string | null {
  if (error instanceof GatewayError && error.message !== "") {
    return error.message
  }
  return null
}

export interface ErrorNoticeProps {
  /** What the request met, as the typed errors leave it. */
  readonly error: unknown
  /** When given, a 重试 button that calls it. */
  readonly onRetry?: () => void
  /** The page's own sentence for a not-found refusal. */
  readonly notFoundMessage?: string
  /** A sentence of the page's own that goes before the refusal's, when the refusal names an
   * action the page was carrying out ("无法提交复现作业："). */
  readonly headline?: string
}

/** What a page shows when its request was refused or met a dead network. */
export function ErrorNotice({
  error,
  onRetry,
  notFoundMessage,
  headline,
}: ErrorNoticeProps): ReactElement {
  if (error instanceof GatewayUnreachableError) {
    // The gateway cannot be reached: the layout swaps this page for its own notice and its 重试
    // while the network is dead, so a page renders nothing of its own for that case.
    return <></>
  }
  const detail = gatewayDetailOf(error)
  const message = errorMessageOf(error, notFoundMessage)
  return (
    <section className="request-error flex flex-col items-start gap-3">
      <div className={cn(politeNoticeClasses, "w-full")}>
        <NoticeFrame tone="warning">
          <p role="status" className="text-foreground">
            {headline === undefined ? message : `${headline}${message}`}
          </p>
          {detail !== null && (
            <p className="error-detail mt-1 text-xs leading-5 break-words text-muted-foreground">
              网关返回：{detail}
            </p>
          )}
        </NoticeFrame>
      </div>
      {onRetry !== undefined && (
        <Button variant="outline" size="sm" onClick={onRetry}>
          重试
        </Button>
      )}
    </section>
  )
}

/** One sentence saying what the page is waiting for; reads to screen readers as it changes. */
export function LoadingNotice({ label }: { readonly label: string }): ReactElement {
  return (
    <p role="status" className="loading-notice flex items-center gap-2 text-sm text-muted-foreground">
      <Spinner />
      {label}
    </p>
  )
}

export interface EmptyNoticeProps {
  /** What is missing, as a heading. */
  readonly title: string
  /** What to do instead, when there is a next step. */
  readonly hint?: ReactNode
  /** A way to act on the hint, when there is one. */
  readonly action?: ReactNode
}

/** What a page shows when the gateway answered and there is nothing to list. */
export function EmptyNotice({ title, hint, action }: EmptyNoticeProps): ReactElement {
  return <EmptyState title={title} hint={hint} action={action} />
}
