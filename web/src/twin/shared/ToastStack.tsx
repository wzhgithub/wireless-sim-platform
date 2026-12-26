/**
 * The notices the twin pages show a person as things change under them (feature 68): that a
 * number on screen is an estimate and that the engine's exact result has replaced it, that the
 * Live Site's boundary refused a change, and that live data has grown stale or its connection
 * has ended.
 *
 * A page pushes a notice through {@link useToasts} and {@link ToastStack} shows the stack. Good
 * news and what is still going are polite (a `status`); a warning and a failure are assertive
 * (an `alert`). A notice goes by itself once it has had its say, except a failure, which is a
 * condition that still holds and stays until the person dismisses it.
 */

import { AlertCircle, CircleCheck, Info, X } from "lucide-react"
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react"
import type { ReactElement, ReactNode } from "react"
import { GatewayError } from "../../api/gatewayClient"
import { Button } from "../../ui/kit"
import { cn } from "../../lib/utils"

export type ToastTone = "info" | "success" | "warning" | "error"

export interface ToastNotice {
  readonly tone: ToastTone
  readonly title: string
  /** A sentence more on what happened and what follows. */
  readonly body?: string
}

export interface Toast extends ToastNotice {
  readonly id: number
}

export interface Toasts {
  readonly toasts: readonly Toast[]
  readonly push: (notice: ToastNotice) => void
  readonly dismiss: (id: number) => void
}

/** How long a notice stays before it goes by itself. */
const HOW_LONG_A_NOTICE_STAYS_MS = 6000

/** The refusal the gateway answers when a change touches what belongs to a Live Site. */
const SITE_BOUNDARY_LOCKED_CODE = "SITE_BOUNDARY_LOCKED"

const ToastsContext = createContext<Toasts | null>(null)

/** Keeps the notices of a page and times the ones that go by themselves. */
export function ToastProvider({ children }: { readonly children: ReactNode }): ReactElement {
  const [toasts, setToasts] = useState<Toast[]>([])
  const nextId = useRef(0)
  const timers = useRef(new Set<number>())

  const dismiss = useCallback((id: number): void => {
    setToasts((current) => current.filter((toast) => toast.id !== id))
  }, [])

  const push = useCallback(
    (notice: ToastNotice): void => {
      nextId.current += 1
      const id = nextId.current
      setToasts((current) => [...current, { ...notice, id }])
      if (notice.tone !== "error") {
        const timer = window.setTimeout(() => {
          timers.current.delete(timer)
          dismiss(id)
        }, HOW_LONG_A_NOTICE_STAYS_MS)
        timers.current.add(timer)
      }
    },
    [dismiss],
  )

  useEffect(() => {
    const pending = timers.current
    return () => {
      // A page that goes away takes its notices with it.
      for (const timer of pending) {
        window.clearTimeout(timer)
      }
      pending.clear()
    }
  }, [])

  const toastsValue = useMemo<Toasts>(() => ({ toasts, push, dismiss }), [toasts, push, dismiss])
  return <ToastsContext.Provider value={toastsValue}>{children}</ToastsContext.Provider>
}

/** The notices of the page: what is showing, and the way to add one or let one go. */
export function useToasts(): Toasts {
  const toasts = useContext(ToastsContext)
  if (toasts === null) {
    throw new Error("useToasts must be used inside ToastProvider")
  }
  return toasts
}

// -- the notices the twin pages name ------------------------------------------------

/** An edit was made and its effect is shown as an estimate, while the engine's exact answer is queued. */
export function estimateStartedNotice(): ToastNotice {
  return {
    tone: "info",
    title: "已按估算显示",
    body: "这些数字是即时估算；引擎的精确重算已排队，算完后会自动替换它们。",
  }
}

/** The engine's exact result has taken the place of an estimate. */
export function estimateReplacedNotice(runId: string): ToastNotice {
  return {
    tone: "success",
    title: "精确结果已替换估算",
    body: `引擎的结果（运行 ${runId}）已替换估算，与基准的差值随之更新。`,
  }
}

/** The notice for a refusal that came from a Live Site's boundary, or null when the error is anything else. */
export function siteLockedRefusal(error: unknown): ToastNotice | null {
  if (!(error instanceof GatewayError) || error.status !== 403 || error.code !== SITE_BOUNDARY_LOCKED_CODE) {
    return null
  }
  return {
    tone: "error",
    title: "现场设备只读",
    body: "这项改动属于现场（Live Site），网关已拒绝。现场设备只被读取，不被修改。",
  }
}

/** A stream's newest event is older than the stream lets a reading count for. */
export function realtimeStaleNotice(streamId: string): ToastNotice {
  return {
    tone: "warning",
    title: "实时数据已过期",
    body: `数据流 ${streamId} 最近的事件已超过有效期，读数可能不再反映现场。`,
  }
}

/** The subscription to a stream ended; the page holds the last events it was sent. */
export function realtimeDisconnectedNotice(streamId: string): ToastNotice {
  return {
    tone: "error",
    title: "实时数据连接已断开",
    body: `与数据流 ${streamId} 的连接已断开，页面显示的是最后一次收到的事件。`,
  }
}

// -- the stack ------------------------------------------------------------------------

const ICON_OF_TONE = {
  info: Info,
  success: CircleCheck,
  warning: AlertCircle,
  error: AlertCircle,
} as const

const FRAME_OF_TONE: Readonly<Record<ToastTone, string>> = {
  info: "border-border bg-card shadow-card",
  success: "border-success/25 bg-success/5",
  warning: "border-warning/40 bg-warning/5",
  error: "border-destructive/40 bg-destructive/5",
}

const MARK_OF_TONE: Readonly<Record<ToastTone, string>> = {
  info: "text-info-text",
  success: "text-success-text",
  warning: "text-warning-text",
  error: "text-destructive",
}

/** The notices of the page, newest last, in a corner over the page's content. */
export function ToastStack({ className }: { readonly className?: string }): ReactElement {
  const { toasts, dismiss } = useToasts()
  return (
    <div className={cn("pointer-events-none fixed right-4 bottom-4 z-50 flex w-full max-w-sm flex-col gap-2", className)}>
      {toasts.map((toast) => {
        const Icon = ICON_OF_TONE[toast.tone]
        const assertive = toast.tone === "warning" || toast.tone === "error"
        return (
          <div
            key={toast.id}
            role={assertive ? "alert" : "status"}
            className={cn("pointer-events-auto flex items-start gap-2.5 rounded-lg border p-3 shadow-card", FRAME_OF_TONE[toast.tone])}
          >
            <Icon aria-hidden="true" className={cn("mt-0.5 size-4 shrink-0", MARK_OF_TONE[toast.tone])} />
            <div className="min-w-0 flex-1 text-sm leading-5">
              <p className="font-medium text-foreground">{toast.title}</p>
              {toast.body !== undefined && <p className="mt-0.5 text-muted-foreground">{toast.body}</p>}
            </div>
            <Button variant="ghost" size="icon-sm" aria-label="关闭提示" className="-mr-1 -mt-1" onClick={() => dismiss(toast.id)}>
              <X />
            </Button>
          </div>
        )
      })}
    </div>
  )
}
