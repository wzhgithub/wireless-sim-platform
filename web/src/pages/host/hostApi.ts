/**
 * The 计算主机 page's one gateway route: what the compute host is and how busy
 * it is right now, as `GET /api/v1/host/status` answers. Every field is a count
 * the gateway keeps or a fact about the host; the accelerator device itself is
 * not measured by the platform, so no utilisation or memory exists here.
 */

import type { GatewayClient } from "../../api/gatewayClient"

/** The shape GET /api/v1/host/status answers with. */
export interface HostStatus {
  /** The host's architecture, for example "linux/amd64". */
  readonly host_arch: string
  /** The accelerator's model, or null when the host has none or cannot name it. */
  readonly gpu_model: string | null
  /** Jobs waiting for a worker, across the whole host. */
  readonly jobs_pending: number
  /** Jobs running right now, across the whole host. */
  readonly jobs_running: number
  /** How many jobs the host executes at the same time. */
  readonly max_job_workers: number
  /** GPU inference slots in total. */
  readonly gpu_worker_slots: number
  /** Inference slots holding a batch right now, or null when the gateway cannot tell. */
  readonly gpu_slots_in_use: number | null
}

/** How often the page asks again, in milliseconds; the design says every one or two seconds. */
export const HOST_REFRESH_INTERVAL_MS = 2000

/** Sends the host status request the page renders. */
export async function loadHostStatus(client: GatewayClient): Promise<HostStatus> {
  return client.request<HostStatus>("GET", "/api/v1/host/status")
}
