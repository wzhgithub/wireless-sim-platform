/**
 * The files the twin's later pages write in the browser (features 54, 55, 60 and 61): a table as
 * CSV, a document as JSON, and the way either is handed to the person.
 *
 * A CSV file is opened afterwards in a spreadsheet, and a spreadsheet runs a cell that begins the
 * way a formula does — after any space before it — whatever it says: it may follow a link or call
 * out to the host. A name that reaches an export is the collector's or the submitter's to choose,
 * so every text cell that reads as a formula is written with a leading apostrophe, which every
 * spreadsheet reads as "the text that follows". This is the console's own way of writing what the
 * gateway's exports write (`spreadsheet_safe` of the job pipeline), and it is what a page falls
 * back to when it writes a file the gateway would otherwise have made.
 */

/** What one cell of a file holds. Nothing measured is null or absent, and is written as an empty cell. */
export type SpreadsheetValue = string | number | boolean | null | undefined

/** A text that begins as a formula does: any spaces, then one of the marks a formula starts with. */
const FORMULA_START = /^\s*[=+\-@]/

/** A text that begins with a tab or a carriage return, which a spreadsheet may read as a command of its own. */
const CONTROL_START = /^[\t\r]/

/** One cell as a spreadsheet may read it without acting on it. Only text can be taken for a formula: a negative number is written as the number it is. */
export function spreadsheetSafe(value: SpreadsheetValue): SpreadsheetValue {
  if (typeof value === "string" && (FORMULA_START.test(value) || CONTROL_START.test(value))) {
    return `'${value}`
  }
  return value
}

/** One cell as CSV writes it: made safe, then quoted when it holds a comma, a quote or a new line. */
function csvCell(value: SpreadsheetValue): string {
  if (value === null || value === undefined) {
    return ""
  }
  const safe = spreadsheetSafe(value)
  const text = typeof safe === "string" ? safe : String(safe)
  return /[",\r\n]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text
}

/** The rows of a table as CSV: a line naming each column, then one line per row, every cell safe to open in a spreadsheet. */
export function csvText(columns: readonly string[], rows: readonly (readonly SpreadsheetValue[])[]): string {
  return `${[columns, ...rows].map((cells) => cells.map(csvCell).join(",")).join("\n")}\n`
}

/** A document as JSON, written to be read; the page adds a final new line as a file has. */
export function jsonDocument(value: unknown): string {
  return `${JSON.stringify(value, null, 2)}\n`
}

/** How long the browser is given to read a file from the address made for it, before the address is let go. */
const ADDRESS_LIFETIME_MS = 1000

/**
 * Hands a file to the person: a file the browser holds, saved under its name. Where the browser
 * keeps no file objects, the text is carried in a data address instead.
 */
export function saveTextFile(filename: string, text: string, mime: string): void {
  const link = document.createElement("a")
  link.download = filename
  if (typeof URL.createObjectURL === "function") {
    const address = URL.createObjectURL(new Blob([text], { type: mime }))
    link.href = address
    link.click()
    // The browser reads the file from the address a moment after the click.
    window.setTimeout(() => URL.revokeObjectURL(address), ADDRESS_LIFETIME_MS)
    return
  }
  link.href = `data:${mime},${encodeURIComponent(text)}`
  link.click()
}
