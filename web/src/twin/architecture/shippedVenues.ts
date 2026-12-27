/**
 * The places the platform ships: the five built-in Digital Twin venues and the high-speed
 * heterogeneous preset. The console lists them before it has asked the gateway anything, and
 * names from here what each one holds — counted from what `presets_examples/venues/` and
 * `presets_examples/high_speed_heterogeneous.py` put in it.
 *
 * The order is the owner's (the record's Q25): the Binjiang park, which the Twin Workspace opens
 * on, then the laboratory, then the small park, the walking campus, the factory and the corridor.
 *
 * What the gateway stores is read beside them (`GET /api/v1/twin/venues`): a stored version of
 * one of these shows its version, and a venue of the signed-in user's own is listed after them.
 */

import type { VenueKind } from "../api/types"
import { TWIN_HIGH_SPEED_PATH, TWIN_WORKBENCH_PATH, withQuery } from "./twinRoutes"

/** What sort of place a venue is, in a word. */
export function venueKindLabel(kind: VenueKind): string {
  const labels: Readonly<Record<VenueKind, string>> = {
    campus_3d: "三维园区",
    indoor_lab: "室内实验室",
    factory: "厂房",
    high_speed_corridor: "高速异构走廊",
  }
  return labels[kind]
}

/** The id of the high-speed heterogeneous preset's venue, which is also its scenario's and scene's id. */
export const HIGH_SPEED_PRESET_ID = "high-speed-hetero"

/** The six places the platform ships, the five venues first: the Binjiang park, then the laboratory (the record's Q25). */
export const SHIPPED_VENUE_IDS = [
  "campus-binjiang",
  "lab-studio",
  "campus-small",
  "campus-walk",
  "factory-demo",
  HIGH_SPEED_PRESET_ID,
] as const

export interface ShippedVenue {
  readonly venueId: string
  readonly name: string
  readonly kind: VenueKind
  /** What the place holds. */
  readonly holds: string
  /** The high-speed heterogeneous preset, rather than one of the five Digital Twin venues. */
  readonly preset: boolean
  /** The page that opens the place. */
  readonly wayIn: { readonly path: string; readonly label: string }
}

const intoWorkbench = (venueId: string, label: string): { readonly path: string; readonly label: string } => ({
  path: withQuery(TWIN_WORKBENCH_PATH, { venue: venueId }),
  label,
})

export const SHIPPED_VENUES: readonly ShippedVenue[] = [
  {
    venueId: "campus-binjiang",
    name: "滨江科创园",
    kind: "campus_3d",
    holds: "1000 m × 600 m 的园区 · 312 栋建筑 · 8 条路线",
    preset: false,
    wayIn: intoWorkbench("campus-binjiang", "打开园区工作台"),
  },
  {
    venueId: "lab-studio",
    name: "实验室",
    kind: "indoor_lab",
    holds: "17.85 m × 6.90 m · 2 路现场设备 · 11 份预计算射线场与 3 次合成参考步行",
    preset: false,
    wayIn: intoWorkbench("lab-studio", "打开实验室工作台"),
  },
  {
    venueId: "campus-small",
    name: "小园区",
    kind: "campus_3d",
    holds: "400 m × 300 m 的小园区 · 13 栋建筑 · 1 条路线",
    preset: false,
    wayIn: intoWorkbench("campus-small", "打开小园区工作台"),
  },
  {
    venueId: "campus-walk",
    name: "步行园区",
    kind: "campus_3d",
    holds: "384 m × 384 m 的步行园区 · 44 栋建筑 · 1 条步行路线",
    preset: false,
    wayIn: intoWorkbench("campus-walk", "打开步行园区工作台"),
  },
  {
    venueId: "factory-demo",
    name: "厂房",
    kind: "factory",
    holds: "120 m × 72 m 的厂房 · 25 个遮挡体 · 3 条路线",
    preset: false,
    wayIn: intoWorkbench("factory-demo", "打开厂房工作台"),
  },
  {
    venueId: HIGH_SPEED_PRESET_ID,
    name: "高速异构走廊",
    kind: "high_speed_corridor",
    holds: "20 座基站 · 1,000 个异构终端 · 60 秒",
    preset: true,
    wayIn: { path: TWIN_HIGH_SPEED_PATH, label: "打开高速异构仿真" },
  },
]
