/**
 * The way a person takes a twin page's numbers away (feature 56). A table of the page's own —
 * the terminals of a window, a station's series — is written in the browser as a CSV file or a
 * JSON document. An export the gateway makes itself (a run's whole window series) is a link to
 * the gateway's file.
 *
 * Every row of a file written here says what it may be trusted for: the run's ConfidenceLevel and
 * the digests of its RunManifest travel with the data, so that a file read on its own, months
 * later, still names the run, the scenario and the build it came from — and says when its numbers
 * were an estimate rather than the engine's.
 */

import { Download } from "lucide-react"
import type { ReactElement } from "react"
import { Button, buttonVariants } from "../../ui/kit"
import { cn } from "../../lib/utils"
import type { TwinRunManifestJson } from "../api/types"

/** What one cell of an export holds. Nothing measured is null, and is written as an empty cell. */
export type ExportValue = string | number | boolean | null | undefined

/** One record, by column name. */
export type ExportRow = Readonly<Record<string, ExportValue>>

/** What the exported numbers may be trusted for. */
export interface ExportProvenance {
  /** The manifest of the run the numbers come from. */
  readonly manifest: TwinRunManifestJson
  /** The numbers are an estimate shown while the engine recomputes, not the engine's own. */
  readonly estimated?: boolean
}

export type ExportFormat = "csv" | "json"

const PROVENANCE_COLUMNS = [
  "run_id",
  "confidence_level",
  "estimated",
  "scenario_canonical_digest",
  "build_plan_digest",
  "engine_image_digest",
] as const

const MIME_OF_FORMAT: Readonly<Record<ExportFormat, string>> = {
  csv: "text/csv;charset=utf-8",
  json: "application/json;charset=utf-8",
}

/** The columns every exported row starts with, in the order they are written. */
function provenanceOf(provenance: ExportProvenance): Record<(typeof PROVENANCE_COLUMNS)[number], string> {
  const { manifest } = provenance
  return {
    run_id: manifest.run_id,
    confidence_level: manifest.confidence_level,
    estimated: String(provenance.estimated === true),
    scenario_canonical_digest: manifest.scenario_canonical_digest,
    build_plan_digest: manifest.build_plan_digest,
    engine_image_digest: manifest.engine_image_digest,
  }
}

/**
 * Text that begins the way a formula does in a spreadsheet: after any spaces, one of the marks a
 * formula starts with. Read as a formula when the file is opened, such a cell would run what it
 * says — so it is written with an apostrophe before it, which every spreadsheet reads as "the
 * text that follows".
 */
const FORMULA_START = /^\s*[=+\-@]/

/** One cell as CSV writes it: quoted when it holds a comma, a quote or a new line. */
function csvCell(value: ExportValue): string {
  if (value === null || value === undefined) {
    return ""
  }
  // Only text can be taken for a formula: a negative number is written as the number it is.
  const text = typeof value === "string" && FORMULA_START.test(value) ? `'${value}` : String(value)
  return /[",\r\n]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text
}

/** The rows as a CSV table: the provenance first, then the page's columns, one line per row. */
export function buildCsv(columns: readonly string[], rows: readonly ExportRow[], provenance: ExportProvenance): string {
  // Written in the order the columns are named, as the object names its fields in that order.
  const leading = Object.values(provenanceOf(provenance))
  const head = [...PROVENANCE_COLUMNS, ...columns].join(",")
  const lines = rows.map((row) => [...leading, ...columns.map((column) => row[column])].map(csvCell).join(","))
  return `${[head, ...lines].join("\n")}\n`
}

/** The rows as one JSON document, with the provenance beside them rather than in every row. */
export function buildExportJson(columns: readonly string[], rows: readonly ExportRow[], provenance: ExportProvenance): string {
  const { manifest } = provenance
  return `${JSON.stringify(
    {
      format: "wsim.twin.export",
      version: 1,
      provenance: {
        run_id: manifest.run_id,
        confidence_level: manifest.confidence_level,
        engine_backend: manifest.engine_backend,
        estimated: provenance.estimated === true,
        run_manifest: {
          scenario_canonical_digest: manifest.scenario_canonical_digest,
          build_plan_digest: manifest.build_plan_digest,
          engine_image_digest: manifest.engine_image_digest,
        },
      },
      columns,
      rows: rows.map((row) => Object.fromEntries(columns.map((column) => [column, row[column] ?? null]))),
    },
    null,
    2,
  )}\n`
}

/** Hands a file to the person: a file the browser holds, or its text as a data address where the browser keeps none. */
function downloadText(filename: string, text: string, mime: string): void {
  const link = document.createElement("a")
  link.download = filename
  if (typeof URL.createObjectURL === "function") {
    const address = URL.createObjectURL(new Blob([text], { type: mime }))
    link.href = address
    link.click()
    // The browser reads the file from the address a moment after the click.
    window.setTimeout(() => URL.revokeObjectURL(address), 1000)
    return
  }
  link.href = `data:${mime},${encodeURIComponent(text)}`
  link.click()
}

export interface ExportRequest {
  readonly label: string
  /** The name of the file the browser saves. */
  readonly filename: string
  readonly format: ExportFormat
  /** The columns in the order they are written, by the names the rows keep them under. */
  readonly columns: readonly string[]
  readonly rows: readonly ExportRow[]
  readonly provenance: ExportProvenance
}

export type ExportButtonProps =
  /** A table of the page's own, written in the browser. */
  | (ExportRequest & {
      /** The rows are still on their way; the button waits for them. */
      readonly pending?: boolean
      readonly href?: undefined
    })
  /** A file the gateway makes itself: the button is the way to that file. */
  | { readonly label: string; readonly filename: string; readonly href: string }

/** Downloads a table of the page as a file, or offers the gateway's own export. */
export function ExportButton(props: ExportButtonProps): ReactElement {
  if (props.href !== undefined) {
    return (
      <a href={props.href} download={props.filename} className={cn(buttonVariants({ variant: "outline", size: "sm" }))}>
        <Download aria-hidden="true" />
        {props.label}
      </a>
    )
  }
  const { label, filename, format, columns, rows, provenance, pending = false } = props
  return (
    <Button
      variant="outline"
      size="sm"
      icon={<Download />}
      disabled={rows.length === 0 || pending}
      onClick={() => {
        const text = format === "csv" ? buildCsv(columns, rows, provenance) : buildExportJson(columns, rows, provenance)
        downloadText(filename, text, MIME_OF_FORMAT[format])
      }}
    >
      {label}
    </Button>
  )
}
