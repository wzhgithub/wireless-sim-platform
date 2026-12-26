/**
 * The places offered in the bar above the scene: the platform's own first, in the order the owner
 * chose — the Binjiang park, then the laboratory — and the venues of the signed-in user's after
 * them, as the gateway stores them (`GET /api/v1/twin/venues`). What the gateway answers is read
 * beside what the console knows of each place; a gateway that refuses or cannot be reached leaves
 * the platform's own places, as the opening view always names them.
 */

import { useEffect, useState } from "react"
import type { GatewayClient } from "../../api/gatewayClient"
import { fetchTwinVenues } from "../api/twinClient"
import type { TwinVenueSummaryJson } from "../api/types"
import { venueChoices } from "../architecture/VenueSelector"
import type { VenueChoice } from "../architecture/VenueSelector"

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
  const choices = venueChoices(stored)
  return { choices, chosen: choices.find((choice) => choice.venueId === chosenId) ?? null }
}
