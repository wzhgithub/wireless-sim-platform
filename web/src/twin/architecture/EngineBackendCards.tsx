/**
 * The engine backends this host can run (features 4 and 13): one card for each of the platform's
 * two engines, saying whether it can be run here and, when it cannot, why.
 *
 * The answer is the gateway's (`GET /api/v1/twin/engines`), read when the page draws it. Until it
 * arrives — and when it cannot be had — both engines are still named, with their state marked as
 * not known, so that a person is never left thinking a missing card means a missing engine.
 */

import { useEffect, useState } from "react"
import type { ReactElement } from "react"
import { useGatewayClient } from "../../session/SessionContext"
import { AlertNotice, Card, Panel, StatusTag } from "../../ui/kit"
import type { Tone } from "../../ui/kit"
import { fetchEngineBackends } from "../api/twinClient"
import type { EngineBackendKind, EngineBackendStatusJson } from "../api/types"
import { engineDescription, engineName, engineReasonWord } from "./twinArchitecture"

/** The platform's two engines, in the order the cards are drawn. */
const KNOWN_BACKENDS: readonly EngineBackendKind[] = ["python_ref", "ns3_5g_lena"]

interface BackendState {
  readonly word: string
  readonly tone: Tone
}

const AVAILABLE: BackendState = { word: "可用", tone: "success" }
const UNAVAILABLE: BackendState = { word: "不可用", tone: "neutral" }
const UNKNOWN: BackendState = { word: "状态未知", tone: "neutral" }

/** The state of a backend, as the gateway's answer gives it. */
function stateOf(backend: EngineBackendStatusJson | undefined): BackendState {
  if (backend === undefined) {
    return UNKNOWN
  }
  return backend.available ? AVAILABLE : UNAVAILABLE
}

/** One backend as the gateway lists it, or undefined when it listed none by that id. */
function listed(backends: readonly EngineBackendStatusJson[], backend: EngineBackendKind): EngineBackendStatusJson | undefined {
  return backends.find((candidate) => candidate.backend === backend)
}

/** Says of each engine whether this host can run it. */
export function EngineBackendCards({ className }: { readonly className?: string }): ReactElement {
  const client = useGatewayClient()
  const [backends, setBackends] = useState<readonly EngineBackendStatusJson[] | null>(null)
  const [failure, setFailure] = useState<unknown>(null)
  const [attempt, setAttempt] = useState(0)

  useEffect(() => {
    let current = true
    fetchEngineBackends(client).then(
      (answer) => {
        if (current) {
          setBackends(answer.backends)
          setFailure(null)
        }
      },
      (error: unknown) => {
        if (current) {
          setBackends(null)
          setFailure(error)
        }
      },
    )
    return () => {
      current = false
    }
  }, [client, attempt])

  const answered = backends ?? []
  // The platform's two engines come first, each as the gateway listed it or as not known; a
  // backend the gateway lists that the console has not heard of comes after them.
  const cards: readonly { readonly id: string; readonly status: EngineBackendStatusJson | undefined }[] = [
    ...KNOWN_BACKENDS.map((backend) => ({ id: backend, status: listed(answered, backend) })),
    ...answered
      .filter((status) => !(KNOWN_BACKENDS as readonly string[]).includes(status.backend))
      .map((status) => ({ id: status.backend, status: status as EngineBackendStatusJson | undefined })),
  ]

  return (
    <Panel
      label="引擎后端"
      description="两个引擎走同一个接口，对上层完全透明；这里说明当前计算主机能运行哪一个。"
      className={className}
    >
      {failure !== null && (
        <AlertNotice onRetry={() => setAttempt((tries) => tries + 1)}>
          无法读取引擎在这台主机上的状态，下面显示的是平台已知的两个引擎。
        </AlertNotice>
      )}
      <div className="grid gap-3 md:grid-cols-2">
        {cards.map(({ id, status }) => (
          <Card key={id} className="flex flex-col gap-3 p-4">
            <article aria-label={engineName(id)} className="flex min-w-0 flex-col gap-2">
              <div className="flex flex-wrap items-center gap-2">
                <h3 className="text-sm leading-5 font-semibold text-foreground">{engineName(id)}</h3>
                <StatusTag tone={stateOf(status).tone}>{stateOf(status).word}</StatusTag>
              </div>
              <p className="text-sm leading-6 text-muted-foreground">{engineDescription(id)}</p>
              <dl className="grid grid-cols-[max-content_minmax(0,1fr)] gap-x-4 gap-y-1 text-sm leading-5">
                <dt className="text-muted-foreground">能力清单版本</dt>
                <dd className="font-mono text-xs leading-5 text-foreground">
                  {status?.engine_capability_api ?? "—"}
                </dd>
                <dt className="text-muted-foreground">镜像摘要</dt>
                <dd className="break-all font-mono text-xs leading-5 text-foreground">{status?.image_digest ?? "—"}</dd>
                {status !== undefined && !status.available && (
                  <>
                    <dt className="text-muted-foreground">原因</dt>
                    <dd className="text-foreground">
                      {engineReasonWord(status.reason)}
                      {status.reason !== null && (
                        <code className="ml-2 font-mono text-xs leading-5 text-muted-foreground">{status.reason}</code>
                      )}
                    </dd>
                  </>
                )}
              </dl>
            </article>
          </Card>
        ))}
      </div>
    </Panel>
  )
}
