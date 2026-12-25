/**
 * The way into a place from the overview (feature 6): the four built-in Digital Twin venues and
 * the high-speed heterogeneous preset, any venue the signed-in user has stored, and what the
 * chosen one holds.
 *
 * The places the platform ships are named whether or not the gateway answers. What the gateway
 * stores is read beside them (`GET /api/v1/twin/venues`): a stored version of a shipped place
 * shows its version, and a venue of the user's own is listed after the shipped ones.
 */

import { useEffect, useState } from "react"
import type { ReactElement } from "react"
import { Link } from "react-router-dom"
import { useGatewayClient } from "../../session/SessionContext"
import { ErrorNotice } from "../../results/RequestStates"
import { LabeledField, Panel, SelectBox } from "../../ui/kit"
import { fetchTwinVenues } from "../api/twinClient"
import type { TwinVenueSummaryJson } from "../api/types"
import { useTerminology } from "../terminology/TerminologyProvider"
import { HIGH_SPEED_PRESET_ID, SHIPPED_VENUES, venueKindLabel } from "./shippedVenues"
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
 * stored under.
 */
export function venueChoices(stored: readonly TwinVenueSummaryJson[]): readonly VenueChoice[] {
  const mine = stored.filter((venue) => venue.owner_user_id !== null)
  const shipped: readonly VenueChoice[] = SHIPPED_VENUES.map((venue) => {
    const versions = stored.filter((entry) => entry.venue_id === venue.venueId)
    const latest = versions.at(-1) ?? null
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

/** The places a person can open, and what the chosen one holds. */
export function VenueSelector({ className }: { readonly className?: string }): ReactElement {
  const client = useGatewayClient()
  const { t } = useTerminology()
  const venueWord = t("Twin Venue")
  const [stored, setStored] = useState<readonly TwinVenueSummaryJson[]>([])
  const [failure, setFailure] = useState<unknown>(null)
  const [chosenId, setChosenId] = useState<string>(SHIPPED_VENUES[0]?.venueId ?? HIGH_SPEED_PRESET_ID)

  useEffect(() => {
    let current = true
    fetchTwinVenues(client).then(
      (answer) => {
        if (current) {
          setStored(answer.venues)
          setFailure(null)
        }
      },
      (error: unknown) => {
        if (current) {
          setStored([])
          setFailure(error)
        }
      },
    )
    return () => {
      current = false
    }
  }, [client])

  const choices = venueChoices(stored)
  const chosen = choices.find((choice) => choice.venueId === chosenId) ?? choices[0]

  return (
    <Panel
      label={venueWord}
      description="四个内置孪生场所与高速异构标配预设；您自己保存的场所列在它们之后。"
      className={className}
    >
      {failure !== null && <ErrorNotice error={failure} headline="无法读取平台保存的场所：" />}
      <div className="grid gap-4 lg:grid-cols-[minmax(0,20rem)_minmax(0,1fr)]">
        <LabeledField label={venueWord} hint="选择一个场所，查看它装有什么，并从这里进入。">
          <SelectBox value={chosen?.venueId ?? ""} onChange={(event) => setChosenId(event.target.value)}>
            {choices.map((choice) => (
              <option key={choice.venueId} value={choice.venueId}>
                {choice.name}
              </option>
            ))}
          </SelectBox>
        </LabeledField>
        {chosen !== undefined && (
          <section
            aria-label="所选场所"
            className="flex min-w-0 flex-col gap-3 rounded-xl border border-border bg-muted/50 p-4"
          >
            <div className="flex flex-wrap items-center gap-2">
              <h3 className="text-base leading-6 font-semibold text-foreground">{chosen.name}</h3>
              <span className="text-xs leading-5 text-muted-foreground">{chosen.kindLabel}</span>
              <span className="text-xs leading-5 text-muted-foreground">
                {chosen.storedVersion === null ? "平台自带" : `已存入平台 · 版本 ${chosen.storedVersion}`}
              </span>
            </div>
            {chosen.holds !== "" && <p className="text-sm leading-6 text-foreground">{chosen.holds}</p>}
            <Link to={chosen.wayIn.path} className="text-link text-sm underline-offset-4 hover:underline">
              {chosen.wayIn.label}
            </Link>
          </section>
        )}
      </div>
    </Panel>
  )
}
