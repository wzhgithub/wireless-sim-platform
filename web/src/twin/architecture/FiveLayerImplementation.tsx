/**
 * The second view of the overview: the platform the twin is built in, as five layers (feature 2).
 * The layer a person works in is at the top — the console — and each layer below it serves the
 * one above, down to the one that takes a Live Site's measurements in. Two concerns run through
 * every layer and are drawn above them: how far a number may be trusted and where it came from,
 * and the boundary of the Live Site with the words a subject reads.
 *
 * Each layer names where its code lives, what it is made of, and the page that shows it at work.
 */

import { Link } from "react-router-dom"
import type { ReactElement } from "react"
import { Badge } from "../../ui/kit"
import { CROSS_CUTTING_THREADS, PLATFORM_LAYERS } from "./twinArchitecture"

/** The platform in five layers, with the two threads that run through them. */
export function FiveLayerImplementation(): ReactElement {
  return (
    <section aria-label="平台五层实现" className="flex min-w-0 flex-col gap-3">
      {CROSS_CUTTING_THREADS.map((thread) => (
        <div
          key={thread.id}
          className="flex flex-wrap items-center gap-x-4 gap-y-2 rounded-xl border border-dashed border-ring/40 bg-link-soft px-5 py-3"
        >
          <h2 className="text-sm leading-5 font-semibold text-link">{thread.name}</h2>
          <span className="flex flex-wrap gap-1.5">
            {thread.concerns.map((concern) => (
              <Badge key={concern} tone="outline" className="bg-card">
                {concern}
              </Badge>
            ))}
          </span>
          <Link to={thread.link.path} className="text-link ml-auto text-sm underline-offset-4 hover:underline">
            {thread.link.label}
          </Link>
        </div>
      ))}

      <div className="flex flex-col gap-3 border-l-2 border-link/30 pl-4 sm:pl-6">
        {PLATFORM_LAYERS.map((layer) => (
          <article
            key={layer.id}
            aria-labelledby={`platform-layer-${layer.id}-heading`}
            className="rounded-xl border border-border bg-card p-5 shadow-card"
          >
            <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
              <h3 id={`platform-layer-${layer.id}-heading`} className="text-base leading-6 font-semibold text-foreground">
                {layer.id} {layer.name}
              </h3>
              <code className="text-xs leading-5 text-muted-foreground">{layer.home}</code>
            </div>
            <ul className="mt-3 flex flex-col gap-1 text-sm leading-6 text-foreground sm:columns-2 sm:gap-x-8">
              {layer.modules.map((module) => (
                <li key={module} className="break-inside-avoid">
                  {module}
                </li>
              ))}
            </ul>
            <nav aria-label={`${layer.id} ${layer.name}的入口`} className="mt-3 flex flex-wrap gap-x-4 gap-y-2">
              {layer.links.map((link) => (
                <Link key={link.path} to={link.path} className="text-link text-sm underline-offset-4 hover:underline">
                  {link.label}
                </Link>
              ))}
            </nav>
          </article>
        ))}
      </div>
    </section>
  )
}
