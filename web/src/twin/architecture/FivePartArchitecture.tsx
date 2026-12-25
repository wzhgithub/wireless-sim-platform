/**
 * The main view of the overview: the Digital Twin as five parts (feature 1). The parts are drawn
 * as they stand together — the physical entity mirrored by the virtual one, which yields the data
 * the services read, and the connections carrying between all four — and then each is a card
 * saying what it is responsible for, which of the eleven perceived layers it holds, what it is in
 * the platform, and where in the console a person follows it.
 *
 * Under the cards, the eleven layers are listed with the parts that hold each, so an engineer can
 * trace a layer a person perceives to the part of the twin that carries it (feature 2).
 */

import { ArrowRight } from "lucide-react"
import type { ReactElement } from "react"
import { Link } from "react-router-dom"
import { Card } from "../../ui/kit"
import { useTerminology } from "../terminology/TerminologyProvider"
import {
  ARCHITECTURE_PARTS,
  PERCEIVED_LAYERS,
  architecturePartOf,
  partsHoldingLayer,
} from "./twinArchitecture"
import type { ArchitecturePart } from "./twinArchitecture"

/** The four parts that stand in a row, from the place itself to what is decided from it. */
const ROW: readonly ArchitecturePart["id"][] = ["physical-entity", "virtual-entity", "twin-data", "twin-services"]

/** The part that carries between the other four. */
const CONNECTIONS: ArchitecturePart["id"] = "connections"

/** Takes the page to a part's card and the keyboard's focus with it. */
export function goToPart(id: string): void {
  const card = document.getElementById(partCardId(id))
  card?.scrollIntoView({ behavior: "smooth", block: "start" })
  card?.focus({ preventScroll: true })
}

/** The id of a part's card. */
const partCardId = (id: string): string => `architecture-part-${id}`

/** The Digital Twin in its five parts, and the eleven layers they hold. */
export function FivePartArchitecture(): ReactElement {
  const { t } = useTerminology()
  return (
    <section aria-label="数字孪生五部分架构" className="flex min-w-0 flex-col gap-4">
      <figure aria-label="五部分连接关系" className="rounded-xl border border-border bg-card p-5 shadow-card">
        <div className="flex flex-col gap-3">
          <ol className="flex flex-wrap items-center justify-center gap-2">
            {ROW.map((id, index) => {
              const part = architecturePartOf(id)
              return (
                <li key={id} className="flex items-center gap-2">
                  {index > 0 && <ArrowRight aria-hidden="true" className="size-4 shrink-0 text-muted-foreground" />}
                  <button
                    type="button"
                    onClick={() => goToPart(id)}
                    className="cursor-pointer rounded-lg border border-border bg-background px-3 py-2 text-left transition-colors hover:border-ring/50 hover:bg-link-soft"
                  >
                    <span className="block text-sm leading-5 font-semibold text-foreground">{part.name}</span>
                    <span className="block text-xs leading-5 text-muted-foreground">{part.englishName}</span>
                  </button>
                </li>
              )
            })}
          </ol>
          <button
            type="button"
            onClick={() => goToPart(CONNECTIONS)}
            className="w-full cursor-pointer rounded-lg border border-dashed border-ring/40 bg-link-soft px-3 py-2 text-center transition-colors hover:border-ring/70"
          >
            <span className="text-sm leading-5 font-medium text-link">
              {architecturePartOf(CONNECTIONS).name} · {architecturePartOf(CONNECTIONS).englishName}
            </span>
            <span className="block text-xs leading-5 text-muted-foreground">贯穿其余四个部分与全部十一个层次</span>
          </button>
        </div>
      </figure>

      <div className="grid gap-4 lg:grid-cols-2">
        {ARCHITECTURE_PARTS.map((part) => (
          <Card
            key={part.id}
            id={partCardId(part.id)}
            tabIndex={-1}
            className="flex min-w-0 flex-col gap-3 p-5 focus-visible:ring-[3px] focus-visible:ring-ring/40"
          >
            <article aria-labelledby={`${partCardId(part.id)}-heading`} className="flex min-w-0 flex-col gap-3">
              <div className="flex min-w-0 flex-col gap-1">
                <h2 id={`${partCardId(part.id)}-heading`} className="text-base leading-6 font-semibold text-foreground">
                  {part.name}
                  <span className="ml-2 text-sm font-normal text-muted-foreground">{part.englishName}</span>
                </h2>
                <p className="text-sm leading-6 text-muted-foreground">{part.definition}</p>
              </div>
              <p className="text-xs leading-5 text-muted-foreground">
                对应层次：
                {part.layers.map((layer) => PERCEIVED_LAYERS.find((candidate) => candidate.index === layer)?.name).join("、")}
              </p>
              <ul className="flex min-w-0 list-disc flex-col gap-1 pl-5 text-sm leading-6 text-foreground marker:text-muted-foreground">
                {part.landsOn.map((say, index) => (
                  <li key={index}>{say(t)}</li>
                ))}
              </ul>
              <nav aria-label={`${part.name}的入口`} className="mt-auto flex flex-wrap gap-x-4 gap-y-2 pt-1">
                {part.links.map((link) => (
                  <Link
                    key={link.path}
                    to={link.path}
                    className="text-link text-sm leading-5 underline-offset-4 hover:underline"
                  >
                    {link.label}
                  </Link>
                ))}
              </nav>
            </article>
          </Card>
        ))}
      </div>

      <section aria-label="十一个感知层次" className="rounded-xl border border-border bg-card p-5 shadow-card">
        <h2 className="text-sm leading-5 font-semibold text-foreground">十一个感知层次与承载它们的部分</h2>
        <ol className="mt-3 divide-y divide-border">
          {PERCEIVED_LAYERS.map((layer) => (
            <li key={layer.index} className="grid gap-x-6 gap-y-1 py-2.5 sm:grid-cols-[minmax(0,14rem)_minmax(0,1fr)]">
              <span className="text-sm leading-6 text-foreground">
                层次 {layer.index} · {layer.name}
              </span>
              <span className="flex flex-wrap gap-x-3 gap-y-1 text-sm leading-6">
                {partsHoldingLayer(layer.index).map((part) => (
                  <button
                    key={part.id}
                    type="button"
                    onClick={() => goToPart(part.id)}
                    className="cursor-pointer text-link underline-offset-4 hover:underline"
                  >
                    {part.name}
                  </button>
                ))}
              </span>
            </li>
          ))}
        </ol>
      </section>
    </section>
  )
}
