/**
 * The console's tokens, read from the one file that names them (`tokens.css`): the stylesheet the
 * browser draws the page with, and the same values as text for what is drawn outside the
 * stylesheet — a chart, on a canvas.
 *
 * A token may name another (`--primary: var(--blue)`); it is read as the colour it names, in the
 * scheme asked for. The light scheme is the root of the file; the dark one changes values under
 * the class `dark` and adds none.
 */

import source from "./tokens.css?raw"
import type { Scheme } from "./theme"

/** Every token of one scheme, by its name (`--background`), each as the value it resolves to. */
export type Tokens = Readonly<Record<string, string>>

/** The file as it is read: its comments are left out, so a token written in a comment is none. */
const stylesheet = source.replace(/\/\*[\s\S]*?\*\//g, "")

/** What stands between the braces of the first rule whose selector is the one named. */
function blockOf(selector: string): string {
  const at = stylesheet.indexOf(selector)
  if (at < 0) {
    throw new Error(`the tokens name no rule "${selector}"`)
  }
  const open = stylesheet.indexOf("{", at)
  let depth = 0
  for (let index = open; index < stylesheet.length; index += 1) {
    const character = stylesheet[index]
    if (character === "{") {
      depth += 1
    } else if (character === "}") {
      depth -= 1
      if (depth === 0) {
        return stylesheet.slice(open + 1, index)
      }
    }
  }
  throw new Error(`the rule "${selector}" of the tokens is not closed`)
}

/** The tokens one rule names, as it writes them: a token may still name another one here. */
function writtenIn(block: string): Map<string, string> {
  const written = new Map<string, string>()
  for (const match of block.matchAll(/(--[a-z0-9-]+)\s*:\s*([^;]+);/g)) {
    written.set(match[1]!, match[2]!.trim())
  }
  return written
}

const light = writtenIn(blockOf(":root"))
const dark = new Map([...light, ...writtenIn(blockOf(".dark"))])

/** What a token comes to once every token it names is read in its place. */
function resolved(name: string, written: Map<string, string>): string {
  const value = written.get(name)
  if (value === undefined) {
    throw new Error(`the tokens do not name "${name}"`)
  }
  return value.replace(/var\((--[a-z0-9-]+)\)/g, (_whole, named: string) => resolved(named, written))
}

function read(written: Map<string, string>): Tokens {
  const tokens: Record<string, string> = {}
  for (const name of written.keys()) {
    tokens[name] = resolved(name, written)
  }
  return tokens
}

const byScheme: Partial<Record<Scheme, Tokens>> = {}

/** Every token of a scheme, each read as the value it comes to. */
export function readTokens(scheme: Scheme): Tokens {
  const readAlready = byScheme[scheme]
  if (readAlready !== undefined) {
    return readAlready
  }
  const tokens = read(scheme === "dark" ? dark : light)
  byScheme[scheme] = tokens
  return tokens
}
