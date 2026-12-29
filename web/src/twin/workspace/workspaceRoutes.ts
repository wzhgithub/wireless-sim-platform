/**
 * The Twin Workspace's parts and their addresses.
 *
 * The Digital Twin is one workspace (ADR-0014, "one place, one screen"): what were nine pages of
 * the navigation — the overview, the workbench, the playback, the high-speed heterogeneous
 * simulation, the comparison of the algorithm engines, the job pipeline, the run data centre, the
 * live data and the demonstrations — are parts of it. Each keeps the address it had, so that a
 * link written before the workspace existed, and a bookmark, still open what they opened: the
 * address names the part the workspace opens on.
 */

import {
  TWIN_ALGORITHMS_PATH,
  TWIN_DATACENTER_PATH,
  TWIN_HIGH_SPEED_PATH,
  TWIN_OVERVIEW_PATH,
  TWIN_PIPELINE_PATH,
  TWIN_PLAYBACK_PATH,
  TWIN_REALTIME_PATH,
  TWIN_WORKBENCH_PATH,
} from "../architecture/twinRoutes"
import { HIGH_SPEED_PRESET_ID } from "../architecture/shippedVenues"

/** The parts of the workspace: its opening view, and each page it gathered. */
export type WorkspacePart =
  | "overview"
  | "workbench"
  | "playback"
  | "high-speed"
  | "algorithms"
  | "pipeline"
  | "datacenter"
  | "realtime"
  | "demos"

/** The library of the factory's demonstrations: the one twin address `twinRoutes` does not name. */
export const TWIN_DEMOS_PATH = "/twin/demos"

/** The workspace's own address, which opens its opening view: what was the Digital Twin's overview. */
export const TWIN_WORKSPACE_PATH = TWIN_OVERVIEW_PATH

/** The address of each part: the address the page it gathered had, which still opens it. */
export const WORKSPACE_PART_PATH: Readonly<Record<WorkspacePart, string>> = {
  overview: TWIN_OVERVIEW_PATH,
  workbench: TWIN_WORKBENCH_PATH,
  playback: TWIN_PLAYBACK_PATH,
  "high-speed": TWIN_HIGH_SPEED_PATH,
  algorithms: TWIN_ALGORITHMS_PATH,
  pipeline: TWIN_PIPELINE_PATH,
  datacenter: TWIN_DATACENTER_PATH,
  realtime: TWIN_REALTIME_PATH,
  demos: TWIN_DEMOS_PATH,
}

/** The name of each part, as the bar above the page and a drawer's heading say it. */
export const WORKSPACE_PART_TITLE: Readonly<Record<WorkspacePart, string>> = {
  overview: "数字孪生工作区",
  workbench: "孪生工作台",
  playback: "运行回放",
  "high-speed": "高速异构仿真",
  algorithms: "算法引擎对比",
  pipeline: "作业链路编排",
  datacenter: "运行数据中心",
  realtime: "实时数据接入",
  demos: "演示实验库",
}

/**
 * Whether a place an address names is the high-speed heterogeneous preset, which the workspace opens
 * as the corridor of its own (`CorridorMode`) rather than as a place.
 */
export function isCorridorPlace(venueId: string | null): boolean {
  return venueId === HIGH_SPEED_PRESET_ID
}

/** Every address under the twin, in the order the registry mounts them: the workspace first. */
export const WORKSPACE_PATHS: readonly string[] = Object.values(WORKSPACE_PART_PATH)

/** The part of the workspace an address opens: its own, or the opening view of any other. */
export function workspacePartOf(pathname: string): WorkspacePart {
  const entry = (Object.entries(WORKSPACE_PART_PATH) as readonly [WorkspacePart, string][]).find(([, path]) => path === pathname)
  return entry?.[0] ?? "overview"
}
