/**
 * The places offered in the bar above the scene (the record's Q1 and Q3): the two of the platform's
 * own that the owner kept — the walking campus, then the Binjiang park — and the venues of the
 * signed-in user's, as the gateway stores them (`GET /api/v1/twin/venues`).
 *
 * The platform's other places are still shipped, each with what it holds and its way into the
 * workbench (`architecture/shippedVenues.ts`); they are only not offered in the bar. A link that
 * names one opens it all the same, and the bar then shows it among the choices by its name, so
 * that a person sees where they are and can come back to it.
 *
 * A gateway that refuses or cannot be reached leaves the platform's own places: what the console
 * knows of each is read beside what the gateway answers, and the opening view says that the stored
 * ones were not read.
 */

import { useEffect, useState } from "react"
import type { GatewayClient } from "../../api/gatewayClient"
import { fetchTwinVenues } from "../api/twinClient"
import type { TwinVenueSummaryJson } from "../api/types"
import { venueChoices } from "../architecture/VenueChoice"
import type { VenueChoice } from "../architecture/VenueChoice"

/** The place the workspace opens on where its address names none: the walking campus of the reference page 课题四 (the record's Q3). */
export const DEFAULT_HOME_VENUE_ID = "campus-walk"

/** The places of the platform the bar offers, in the owner's order: the walking campus, then the Binjiang park (the record's Q1). */
export const FEATURED_VENUE_IDS: readonly string[] = ["campus-walk", "campus-binjiang"]

/**
 * The places the bar offers, of all the console knows: the platform's featured ones in their own
 * order, then the venues of the signed-in user's, then — where the address names a place that is
 * neither — that place, so that it is chosen by its name and not by its id alone. A place nobody
 * knows is not added: the bar shows its id as it stands.
 */
export function offeredPlaces(choices: readonly VenueChoice[], requestedId: string | null): readonly VenueChoice[] {
  const featured = FEATURED_VENUE_IDS.flatMap((venueId) => choices.filter((choice) => choice.venueId === venueId))
  const own = choices.filter((choice) => choice.own)
  const offered = [...featured, ...own]
  const requested = requestedId === null ? undefined : choices.find((choice) => choice.venueId === requestedId)
  return requested !== undefined && !offered.some((choice) => choice.venueId === requested.venueId) ? [...offered, requested] : offered
}

/** The places offered to the bar, and the one chosen among them. */
export function useVenueChoices(client: GatewayClient, chosenId: string | null): { readonly choices: readonly VenueChoice[]; readonly chosen: VenueChoice | null } {
  const [stored, setStored] = useState<readonly TwinVenueSummaryJson[]>([])
  useEffect(() => {
    let current = true
    fetchTwinVenues(client).then(
      (answer) => {
        if (current) {
          setStored(answer.venues)
        }
      },
      // The platform's own places stand whatever the gateway answers of the ones it stores.
      () => undefined,
    )
    return () => {
      current = false
    }
  }, [client])
  const choices = offeredPlaces(venueChoices(stored), chosenId)
  return { choices, chosen: choices.find((choice) => choice.venueId === chosenId) ?? null }
}
