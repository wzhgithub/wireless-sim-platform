import { useCallback, useEffect, useRef, useState } from "react"
import type { ReactElement } from "react"
import { GatewayError, GatewayUnreachableError, NotSignedInError } from "../../api/gatewayClient"
import { useGatewayClient } from "../../session/SessionContext"
import { HOST_REFRESH_INTERVAL_MS, loadHostStatus } from "./hostApi"
import type { HostStatus } from "./hostApi"
import "./host.css"

/**
 * The 计算主机 page: how busy the compute host is, for any signed-in user.
 *
 * It asks `GET /api/v1/host/status` once when it opens and then again every few
 * seconds, so a user who leaves it open watches the host work. Every number is
 * one the gateway keeps — jobs it holds, limits it enforces, inference slots it
 * hands out. The platform measures nothing about the accelerator device itself,
 * and the page says so: no utilisation and no memory is shown, and what the
 * gateway cannot tell (an unnamed GPU model, uncountable slots) reads 未知 rather
 * than an invented number.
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
    <section className="host-page">
      <h1>计算主机</h1>
      {status === null && loading && <p role="status">正在加载主机状态…</p>}
      {error !== null && (
        <p role="alert">
          {error}
          <button type="button" onClick={() => void load()}>
            重试
          </button>
        </p>
      )}
      {status !== null && (
        <>
          <dl className="host-stats">
            <div className="host-stat">
              <dt>主机架构</dt>
              <dd>{status.host_arch}</dd>
            </div>
            <div className="host-stat">
              <dt>GPU 型号</dt>
              <dd>{status.gpu_model ?? "未知"}</dd>
            </div>
            <div className="host-stat">
              <dt>排队中的作业</dt>
              <dd>{status.jobs_pending}</dd>
            </div>
            <div className="host-stat">
              <dt>正在运行的作业</dt>
              <dd>{status.jobs_running}</dd>
            </div>
            <div className="host-stat">
              <dt>同时执行的作业数上限</dt>
              <dd>{status.max_job_workers}</dd>
            </div>
            <div className="host-stat">
              <dt>GPU 推理槽位</dt>
              <dd>
                在用 {status.gpu_slots_in_use === null ? "未知" : status.gpu_slots_in_use}／共 {status.gpu_worker_slots}
              </dd>
            </div>
          </dl>
          <p className="host-note">平台不测量加速器本身的利用率与显存占用，因此这里不显示这些信息。</p>
          <p className="host-note">页面每隔几秒自动刷新一次。</p>
        </>
      )}
    </section>
  )
}
