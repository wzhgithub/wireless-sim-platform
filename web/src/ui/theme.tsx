/**
 * The console's theme: which scheme the page is drawn in, and who decides it.
 *
 * The design system (src/index.css) names every value twice, in the light scheme and in the dark
 * one; the dark one holds wherever the page's root carries the class `dark`. By default the page
 * follows the system's setting and changes with it; a person who prefers another scheme chooses
 * it in the console's header, and the console remembers the choice on that machine for the page's
 * own use.
 */

import { createContext, useContext, useEffect, useState } from "react"
import type { ReactElement } from "react"

const DARK_SCHEME = "(prefers-color-scheme: dark)"

/** Where the console keeps a chosen scheme: a setting of this console, on this machine. */
const CHOSEN_SCHEME = "wsim.color-scheme"

export type Scheme = "light" | "dark"

/** What a person chose: a scheme, or to follow the system's. */
export type SchemeChoice = Scheme | "system"

export interface Theme {
  /** What was chosen. */
  readonly choice: SchemeChoice
  /** The scheme the page is drawn in now. */
  readonly scheme: Scheme
  readonly choose: (choice: SchemeChoice) => void
}

function readChoice(): SchemeChoice {
  try {
    const stored = window.localStorage.getItem(CHOSEN_SCHEME)
    return stored === "light" || stored === "dark" || stored === "system" ? stored : "system"
  } catch {
    return "system"
  }
}

/** Whether the system asks for the dark scheme now; it follows the person changing it. */
function useSystemDark(): boolean {
  const [dark, setDark] = useState<boolean>(() => window.matchMedia?.(DARK_SCHEME).matches ?? false)
  useEffect(() => {
    const query = window.matchMedia?.(DARK_SCHEME)
    if (query === undefined) {
      return
    }
    const onChange = (event: MediaQueryListEvent): void => setDark(event.matches)
    query.addEventListener("change", onChange)
    return () => query.removeEventListener("change", onChange)
  }, [])
  return dark
}

const followsSystem: Theme = {
  choice: "system",
  scheme: "light",
  choose: () => undefined,
}

const ThemeContext = createContext<Theme>(followsSystem)

/** The theme around every page of the console. */
export function ThemeProvider({ children }: { children: ReactElement }): ReactElement {
  const [choice, setChoice] = useState<SchemeChoice>(readChoice)
  const systemDark = useSystemDark()
  const scheme: Scheme = choice === "system" ? (systemDark ? "dark" : "light") : choice

  useEffect(() => {
    const root = document.documentElement
    const wasDark = root.classList.contains("dark")
    const wasDrawnAs = root.style.colorScheme
    root.classList.toggle("dark", scheme === "dark")
    // The browser's own parts — a scroll bar, a drop-down list's panel, a tick in a box — are
    // drawn in the scheme of the page too.
    root.style.colorScheme = scheme
    return () => {
      // A page drawn in a theme of its own, and then taken away, leaves the root as it found it.
      root.classList.toggle("dark", wasDark)
      root.style.colorScheme = wasDrawnAs
    }
  }, [scheme])

  return (
    <ThemeContext.Provider
      value={{
        choice,
        scheme,
        choose: (next) => {
          setChoice(next)
          try {
            window.localStorage.setItem(CHOSEN_SCHEME, next)
          } catch {
            // The machine does not let the console remember: the choice holds for this page only.
          }
        },
      }}
    >
      {children}
    </ThemeContext.Provider>
  )
}

/**
 * The scheme and the choice, for the header's switch. Outside the console's theme — as a test
 * renders a page — the answer is the system's, with nothing to choose.
 */
export function useTheme(): Theme {
  return useContext(ThemeContext)
}

/** The scheme a page is drawn in now: "dark" or "light". */
export function useColorScheme(): Scheme {
  return useContext(ThemeContext).scheme
}
