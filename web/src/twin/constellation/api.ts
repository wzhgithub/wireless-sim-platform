/**
 * The Constellation View's door to the gateway: the two routes it sends to, and the span and the
 * step it asks a view by.
 *
 * Every request goes through the console's own {@link GatewayClient.request}, so it carries the
 * session's credentials and every refusal comes back as one typed error. The paths are the
 * gateway's own, relative to the origin the console was served from; nothing here names a host.
 */

import type { GatewayClient } from "../../api/gatewayClient"
import type { ConstellationListJson, ConstellationSummaryJson, ConstellationViewJson } from "./types"

/** GET: the constellations the platform ships. */
export const CONSTELLATIONS_PATH = "/api/v1/constellations"

/** GET: one constellation over a span of simulation time. `ref` names a constellation as a run does. */
export function constellationViewPath(
  ref: string,
  span: { readonly fromS: number; readonly toS: number; readonly stepS: number },
): string {
  const query = `from_s=${span.fromS}&to_s=${span.toS}&step_s=${span.stepS}`
  return `${CONSTELLATIONS_PATH}/${encodeURIComponent(ref)}/view?${query}`
}

/** The longest span a view asks for: twenty minutes of the simulation. A lower orbit moves far
 * within it, and a higher one is seen not to move, which is the truth of it over such a time. */
export const LONGEST_SPAN_S = 1200

/** The steps, in seconds, a view asks by — the ones a person reads on a control of time. */
export const THE_STEPS_A_VIEW_ASKS_BY: readonly number[] = [1, 2, 5, 10, 15, 30, 60]

/** The most positions a view asks an answer to hold: about two megabytes as the gateway writes
 * it, which a browser takes in at once. The gateway's own bound is wider (`MAX_POSITIONS`). */
export const MOST_POSITIONS_A_VIEW_ASKS_FOR = 200_000

/** How many instants a span holds at a step, the first and the last included. */
export const samplesIn = (spanS: number, stepS: number): number => Math.floor(spanS / stepS) + 1

/** The span a view asks of a constellation: one orbit of its lowest shell, or twenty minutes,
 * whichever is shorter. */
export function chooseSpanS(constellation: Pick<ConstellationSummaryJson, "shells">): number {
  const shortestOrbit = Math.min(...constellation.shells.map((shell) => shell.orbit_period_s))
  return Math.min(shortestOrbit, LONGEST_SPAN_S)
}

/** The least step a view asks by whose answer over the span holds at most
 * {@link MOST_POSITIONS_A_VIEW_ASKS_FOR} positions; the longest step, when even that does not. */
export function chooseStepS(
  constellation: Pick<ConstellationSummaryJson, "satellite_count">,
  spanS: number,
): number {
  const fits = (step: number): boolean =>
    constellation.satellite_count * samplesIn(spanS, step) <= MOST_POSITIONS_A_VIEW_ASKS_FOR
  return THE_STEPS_A_VIEW_ASKS_BY.find(fits) ?? THE_STEPS_A_VIEW_ASKS_BY[THE_STEPS_A_VIEW_ASKS_BY.length - 1] ?? 60
}

/** The constellations the platform ships, in the order it lists them. */
export function fetchConstellationList(client: GatewayClient): Promise<ConstellationListJson> {
  return client.request<ConstellationListJson>("GET", CONSTELLATIONS_PATH)
}

/** One constellation over a span of simulation time: every satellite's place at each instant. */
export function fetchConstellationView(
  client: GatewayClient,
  ref: string,
  span: { readonly fromS: number; readonly toS: number; readonly stepS: number },
): Promise<ConstellationViewJson> {
  return client.request<ConstellationViewJson>("GET", constellationViewPath(ref, span))
}
