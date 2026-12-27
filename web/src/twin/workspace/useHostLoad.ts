/**
 * The load of the compute host for the bar above the scene: read from `GET /api/v1/host/status`
 * every couple of seconds, as the 计算主机 page reads it. The bar shows the host's load as a
 * convenience beside the run: a refusal or a network that cannot be reached leaves the dash the
 * bar draws for what it does not know, and is told of nowhere else — the session's own notice
 * says when the gateway cannot be reached at all.
 */

import { useEffect, useState } from "react"
import type { GatewayClient } from "../../api/gatewayClient"
import { HOST_REFRESH_INTERVAL_MS, loadHostStatus } from "../../pages/host/hostApi"
import type { HostLoad } from "./TwinStatusBar"

/** The host's load, read again while the page is on screen; null until it is read. */
export function useHostLoad(client: GatewayClient): HostLoad | null {
  const [host, setHost] = useState<HostLoad | null>(null)
  useEffect(() => {
    let current = true
    let timer: number | undefined
    const read = (): void => {
      loadHostStatus(client).then(
        (status) => {
          if (current) {
            setHost(status)
          }
        },
        () => undefined,
      ).finally(() => {
        if (current) {
          timer = window.setTimeout(read, HOST_REFRESH_INTERVAL_MS)
        }
      })
    }
    read()
    return () => {
      current = false
      if (timer !== undefined) {
        window.clearTimeout(timer)
      }
    }
  }, [client])
  return host
}
