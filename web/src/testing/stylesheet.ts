/**
 * One rule of one of the console's own style sheets, as its file writes it.
 *
 * The test runner hands a stylesheet to a test as an empty module, so a test cannot read from the
 * simulated browser what a page's own rule says (the runner's browser lays nothing out either). A
 * rule a page's layout rests on — a cell that must wrap, a row that must fold — is read from the
 * file instead, and a test pairs it with what the page's markup says: the cell carries the class
 * the rule names.
 */

/**
 * The text of one rule — its selector to its closing brace — or a failure naming what is absent.
 * Inside a media block when `media` is given: the block's condition as the file writes it
 * (`(max-width: 47.99rem)`), and the rule as it stands in that block.
 */
export async function stylesheetRule(path: string, selector: string, media?: string): Promise<string> {
  // Named in two steps: the console's type checker knows the browser's modules, not Node's.
  const specifier = ["node", "fs"].join(":")
  const fs = (await import(specifier)) as { readFileSync(file: string, encoding: string): string }
  const sheet = fs.readFileSync(path, "utf8")
  let from = 0
  if (media !== undefined) {
    const block = sheet.indexOf(`@media ${media} {`)
    if (block < 0) {
      throw new Error(`${path} has no block for ${media}`)
    }
    from = block
  }
  const start = sheet.indexOf(`${selector} {`, from)
  if (start < 0) {
    throw new Error(`${path} has no rule for ${selector}${media === undefined ? "" : ` in its block for ${media}`}`)
  }
  return sheet.slice(start, sheet.indexOf("}", start))
}
