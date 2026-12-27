/**
 * The places the console offers, as choices, and the card of the one chosen (feature 6): the
 * four built-in Digital Twin venues and the high-speed heterogeneous preset, and any venue the
 * signed-in user has stored.
 *
 * The places the platform ships are named whether or not the gateway answers. What the gateway
 * stores is read beside them (`GET /api/v1/twin/venues`): a stored version of a shipped place
 * shows its version, and a venue of the user's own is listed after the shipped ones.
 */

import type { ReactElement } from "react"
import { Link } from "react-router-dom"
import { cn } from "../../lib/utils"
import type { TwinVenueSummaryJson } from "../api/types"
import { newestOf } from "../../lib/version"
import { SHIPPED_VENUES, venueKindLabel } from "./shippedVenues"
import { TWIN_WORKBENCH_PATH, withQuery } from "./twinRoutes"
import type { ShippedVenue } from "./shippedVenues"

/** One place offered. */
export interface VenueChoice {
  readonly venueId: string
  readonly name: string
  /** What the place holds, when the console knows. */
  readonly holds: string
  readonly kindLabel: string
  /** The version the gateway stores this place under; null when it stores none the user may see. */
  readonly storedVersion: string | null
  /** Whether the place belongs to the signed-in user rather than to the platform. */
  readonly own: boolean
  readonly wayIn: ShippedVenue["wayIn"]
}

/**
 * The places offered: the platform's own first, in their own order, and then the venues of the
 * signed-in user's. A stored version of a shipped place gives it the name and the version it is
 * stored under; where the gateway stores more than one version of a place — a store seeded before
 * the place changed keeps the earlier one beside the newest — the place is offered at its newest
 * version, whatever order the gateway lists them in.
 */
export function venueChoices(stored: readonly TwinVenueSummaryJson[]): readonly VenueChoice[] {
  const mine = stored.filter((venue) => venue.owner_user_id !== null)
  const shipped: readonly VenueChoice[] = SHIPPED_VENUES.map((venue) => {
    const versions = stored.filter((entry) => entry.venue_id === venue.venueId)
    const latest = newestOf(versions, (entry) => entry.version)
    return {
      venueId: venue.venueId,
      name: latest?.name ?? venue.name,
      holds: venue.holds,
      kindLabel: venueKindLabel(latest?.kind ?? venue.kind),
      storedVersion: latest?.version ?? null,
      own: false,
      wayIn: venue.wayIn,
    }
  })
  const own: readonly VenueChoice[] = mine
    .filter((venue) => !SHIPPED_VENUES.some((shippedVenue) => shippedVenue.venueId === venue.venue_id))
    .map((venue) => ({
      venueId: venue.venue_id,
      name: venue.name,
      holds: "",
      kindLabel: venueKindLabel(venue.kind),
      storedVersion: venue.version,
      own: true,
      wayIn: { path: withQuery(TWIN_WORKBENCH_PATH, { venue: venue.venue_id }), label: "打开工作台" },
    }))
  return [...shipped, ...own]
}

/**
 * The place the bar above the scene has chosen: what it is, what it holds, and the way into it
 * (feature 6, as the Twin Workspace draws it). The place is chosen once, in the bar — never again
 * in the panel — so the card is the chosen place's alone, drawn at the width of the panel it
 * stands in, where a card laid out beside a select would be cut off by the panel's edge.
 */
export function VenueCard({ place, className }: { readonly place: VenueChoice; readonly className?: string }): ReactElement {
  return (
    <section aria-label="所选场所" className={cn("flex min-w-0 flex-col gap-3 rounded-xl border border-border bg-muted/50 p-4", className)}>
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="text-base leading-6 font-semibold text-foreground">{place.name}</h3>
        <span className="text-xs leading-5 text-muted-foreground">{place.kindLabel}</span>
        <span className="text-xs leading-5 text-muted-foreground">
          {place.storedVersion === null ? "平台自带" : `已存入平台 · 版本 ${place.storedVersion}`}
        </span>
      </div>
      {place.holds !== "" && <p className="text-sm leading-6 text-foreground">{place.holds}</p>}
      <Link to={place.wayIn.path} className="text-link text-sm underline-offset-4 hover:underline">
        {place.wayIn.label}
      </Link>
    </section>
  )
}
