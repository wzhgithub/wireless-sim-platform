import { useCallback, useEffect, useRef, useState } from "react"
import type { ReactElement } from "react"
import { Activity, Cpu, Gauge, Hourglass } from "lucide-react"
import { GatewayError, GatewayUnreachableError, NotSignedInError } from "../../api/gatewayClient"
import { LoadingNotice } from "../../results/RequestStates"
import { useGatewayClient } from "../../session/SessionContext"
import { AlertNotice, DescriptionList, PageHeader, Panel, StatCard, StatGrid, StatusTag } from "../../ui/kit"
import type { Tone } from "../../ui/kit"
import { HOST_REFRESH_INTERVAL_MS, loadHostStatus } from "./hostApi"
import type { HostStatus } from "./hostApi"

/**
 * The 计算主机 page: how busy the compute host is, for any signed-in user.
 *
 * It asks `GET /api/v1/host/status` once when it opens and then again every few
 * seconds, so a user who leaves it open watches the host work. The page leads
 * with the numbers a person opens it for — the jobs the host runs at once, the
 * slots its accelerator shares, the jobs waiting, the jobs it allows at once —
 * on the tint of what each says, directly under the heading. Under them one
 * card says what the host is, what it is doing and what it allows at the same
 * time: three short blocks side by side, each a title over its labelled values,
 * set apart by hairlines, with the host's state as a tag on the card's line.
 * Every number is one the gateway keeps. The platform
 * measures nothing about the accelerator device itself, and the page says so:
 * no utilisation and no memory is shown, and what the gateway cannot tell (an
 * unnamed GPU model, uncountable slots) reads 未知 rather than an invented
 * number.
 */

interface HostPageProps {
  /** How often the page asks again, in milliseconds; tests shorten it. */
  readonly refreshIntervalMs?: number
}

export function HostPage({ refreshIntervalMs = HOST_REFRESH_INTERVAL_MS }: HostPageProps): ReactElement {
  const client = useGatewayClient()
  const [status, setStatus] = useState<HostStatus | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  // One request away at a time: a slow answer never piles the interval's ticks up.
  const asking = useRef(false)

  const load = useCallback(async (): Promise<void> => {
    if (asking.current) {
      return
    }
    asking.current = true
    try {
      const next = await loadHostStatus(client)
      setStatus(next)
      setError(null)
    } catch (caught) {
      if (caught instanceof NotSignedInError || caught instanceof GatewayUnreachableError) {
        // The session's own place says these: a 401 sends the user to the sign-in
        // form, and a dead network swaps the page for the unreachable notice.
        return
      }
      if (caught instanceof GatewayError) {
        setError(`主机状态加载失败。${caught.message}`)
      } else {
        setError("主机状态加载失败。")
      }
    } finally {
      asking.current = false
      setLoading(false)
    }
  }, [client])

  useEffect(() => {
    void load()
    const timer = window.setInterval(() => void load(), refreshIntervalMs)
    return () => {
      window.clearInterval(timer)
    }
  }, [load, refreshIntervalMs])

  return (
    <section className="flex min-w-0 flex-col gap-6">
      <PageHeader
        title="计算主机"
        description="网关所在的主机此刻的状态：它是什么，正在做什么，允许同时做多少。"
      />
      {status === null && loading && <LoadingNotice label="正在加载主机状态…" />}
      {error !== null && (
        <AlertNotice onRetry={() => void load()}>
          <p>{error}</p>
        </AlertNotice>
      )}
      {status !== null && (
        <>
          <StatGrid>
            <StatCard label="正在运行" value={String(status.jobs_running)} icon={<Activity />} tone="processing" />
            <StatCard label="推理槽位" value={`${gpuSlots(status).inUse} / ${gpuSlots(status).total}`} icon={<Cpu />} />
            <StatCard label="排队等待" value={String(status.jobs_pending)} icon={<Hourglass />} tone="warning" />
            <StatCard label="作业并发上限" value={String(status.max_job_workers)} icon={<Gauge />} />
          </StatGrid>
          {/* Three short blocks inside one card: what the host is, what it is doing and what it
              allows at once, side by side on a wide window and each the width of the card below
              that, set apart by hairlines. */}
          <Panel label="主机状态" extra={<WorkStateTag status={status} />} flush>
            <div className="grid min-w-0 divide-y divide-border md:grid-cols-3 md:divide-x md:divide-y-0">
              <Panel level={3} label="主机" className="p-5">
                <DescriptionList
                  className="host-stats"
                  items={[
                    { label: "主机架构", content: status.host_arch },
                    { label: "GPU 型号", content: status.gpu_model ?? "未知" },
                  ]}
                />
              </Panel>
              <Panel level={3} label="作业" className="p-5">
                <DescriptionList
                  className="host-stats"
                  items={[
                    { label: "排队中的作业", content: status.jobs_pending },
                    { label: "正在运行的作业", content: status.jobs_running },
                  ]}
                />
              </Panel>
              <Panel level={3} label="容量" className="p-5">
                <DescriptionList
                  className="host-stats"
                  items={[
                    { label: "同时执行的作业数上限", content: status.max_job_workers },
                    {
                      label: "GPU 推理槽位",
                      content: gpuSlotsText(status),
                    },
                  ]}
                />
                <div className="flex flex-col gap-1">
                  <p className="text-xs leading-5 text-muted-foreground">
                    平台不测量加速器本身的利用率与显存占用，因此这里不显示这些信息。
                  </p>
                  <p className="text-xs leading-5 text-muted-foreground">页面每隔几秒自动刷新一次。</p>
                </div>
              </Panel>
            </div>
          </Panel>
        </>
      )}
    </section>
  )
}

/**
 * The GPU's inference slots, from the two numbers the gateway keeps — the one
 * source both readings of the fact take, so they cannot disagree on a number.
 * The stat card leads with the pair alone (`1 / 2`); the 容量 panel's labelled
 * row carries the same pair in its full phrasing (在用 1／共 2), which a stat
 * card of the four-up grid has no room for at a narrow window.
 */
function gpuSlots(status: HostStatus): { readonly inUse: string; readonly total: number } {
  return {
    inUse: status.gpu_slots_in_use === null ? "未知" : String(status.gpu_slots_in_use),
    total: status.gpu_worker_slots,
  }
}

/** The GPU's inference slots as the 容量 panel writes them. */
function gpuSlotsText(status: HostStatus): string {
  const slots = gpuSlots(status)
  return `在用 ${slots.inUse}／共 ${slots.total}`
}

/** The host's state in a word, read from what it holds right now. */
function hostStateOf(status: HostStatus): { readonly tone: Tone; readonly label: string } {
  if (status.jobs_running > 0) {
    return { tone: "processing", label: "正在运行作业" }
  }
  if (status.jobs_pending > 0) {
    return { tone: "warning", label: "作业排队中" }
  }
  return { tone: "neutral", label: "空闲" }
}

/** The state of the host's work, at the end of the 主机 panel's heading line. */
function WorkStateTag({ status }: { readonly status: HostStatus }): ReactElement {
  const state = hostStateOf(status)
  return <StatusTag tone={state.tone}>{state.label}</StatusTag>
}
