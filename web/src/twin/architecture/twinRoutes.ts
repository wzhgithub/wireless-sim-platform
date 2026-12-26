/**
 * The console's routes into the Digital Twin, named once.
 *
 * The overview is the door to the rest: its architecture page leads to every other twin page
 * from the part of the twin that page carries. A page of a later slice is mounted at the route
 * named here when it is added to the console's registry.
 */

/** The Digital Twin's overview: its architecture, in two views. */
export const TWIN_OVERVIEW_PATH = "/twin"

/** The playback of a run, window by window, over the venue it ran in. */
export const TWIN_PLAYBACK_PATH = "/twin/playback"

/** The workbench: the scene as it runs, edited as it goes. */
export const TWIN_WORKBENCH_PATH = "/twin/workbench"

/** The high-speed heterogeneous network simulation. */
export const TWIN_HIGH_SPEED_PATH = "/twin/high-speed"

/** The comparison of the algorithm engines. */
export const TWIN_ALGORITHMS_PATH = "/twin/algorithms"

/** The job pipeline's orchestration. */
export const TWIN_PIPELINE_PATH = "/twin/pipeline"

/** The run data center. */
export const TWIN_DATACENTER_PATH = "/twin/datacenter"

/** The live data a Live Site sends, as it arrives. */
export const TWIN_REALTIME_PATH = "/twin/realtime"

/** A route with a query string: the pairs in a fixed order, each value sent as a query value. */
export function withQuery(path: string, query: Readonly<Record<string, string | number | undefined>>): string {
  const pairs = Object.entries(query).flatMap(([key, value]) =>
    value === undefined ? [] : [`${key}=${encodeURIComponent(String(value))}`],
  )
  return pairs.length === 0 ? path : `${path}?${pairs.join("&")}`
}
