/**
 * The console's theme: the component library's, set once for every page.
 *
 * Three things are set on top of the library's own look: the typefaces of the system (the
 * gateway's security policy lets no font come from a network address), a rounder corner and a
 * background of the page's own, and the scheme the person reading prefers — the page follows the
 * system's light or dark setting and changes with it, as the console's first stylesheet did.
 *
 * The values of the theme are also published as style variables on the element that holds the
 * console (`--c-…`), for the few parts the console styles itself: the shell, the tables, the
 * topology canvas and the charts. A stylesheet names each with a fallback, so a page rendered
 * outside the console — as a test renders one — still has a colour.
 */

import { useEffect, useState } from "react"
import type { CSSProperties, ReactElement } from "react"
import { App as AntApp, ConfigProvider, theme } from "antd"
import type { ThemeConfig } from "antd"
import zhCN from "antd/locale/zh_CN"

const DARK_SCHEME = "(prefers-color-scheme: dark)"

/**
 * The text steps of the scheme's error and success colours, for sentences a page
 * reports in. The algorithm's own `colorError` / `colorSuccess` are marks' colours:
 * on the page's ground they read at barely 3:1 (light `colorSuccess` under 2.3:1),
 * while the palette's darker step keeps the hue and reads as text. On the dark
 * scheme the algorithm's hover step is the lighter one, and it reads.
 */
const LIGHT_ERROR_TEXT = "#cf1322" // the palette's red-7: 5.6:1 on white, 5.1:1 on the page's ground
const LIGHT_SUCCESS_TEXT = "#237804" // the palette's green-8: 5.6:1 on white, 5.1:1 on the page's ground

/** The console's colours and measures, on top of what the scheme's own algorithm derives. */
function consoleTheme(dark: boolean): ThemeConfig {
  return {
    token: {
      colorPrimary: "#2563eb",
      colorInfo: "#2563eb",
      borderRadius: 8,
      // The page's ground: a quieter grey than the algorithm's, in either scheme.
      colorBgLayout: dark ? "#0f1115" : "#f3f5fa",
    },
  }
}

/** Whether the system asks for the dark scheme now; it follows the person changing it. */
function useDarkScheme(): boolean {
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

/** Holds the console and carries the theme's values as style variables for its own stylesheet. */
function ThemeRoot({ dark, children }: { dark: boolean; children: ReactElement }): ReactElement {
  const { token } = theme.useToken()
  const variables = {
    "--c-accent": token.colorPrimary,
    // A link's colour has to read on the scheme's own ground: the primary colour is a step too
    // dark on the dark one, where its hover colour is the lighter step.
    "--c-link": dark ? token.colorPrimaryHover : token.colorPrimary,
    // The keyboard's outline and the drawn inputs' hover and focus borders read the same way:
    // the quiet step the ground needs on the dark scheme is the primary colour's hover step.
    "--c-focus": dark ? token.colorPrimaryHover : token.colorPrimary,
    "--c-accent-soft": token.colorPrimaryBg,
    "--c-text": token.colorText,
    "--c-muted": token.colorTextSecondary,
    "--c-faint": token.colorTextTertiary,
    "--c-bg": token.colorBgLayout,
    "--c-surface": token.colorBgContainer,
    "--c-surface-alt": token.colorFillQuaternary,
    "--c-border": token.colorBorderSecondary,
    "--c-split": token.colorSplit,
    "--c-hover": token.controlItemBgHover,
    "--c-success": token.colorSuccess,
    // The steps that carry a sentence: `colorSuccess`/`colorError` themselves stay for the
    // marks (a status tag's ground, a notice's rule) that only ask 3:1 of their colour.
    "--c-success-text": dark ? token.colorSuccess : LIGHT_SUCCESS_TEXT,
    "--c-warning": token.colorWarning,
    "--c-error": token.colorError,
    "--c-error-text": dark ? token.colorErrorHover : LIGHT_ERROR_TEXT,
    "--c-radius": `${token.borderRadius}px`,
    "--c-shadow": token.boxShadowTertiary,
    "--c-font": token.fontFamily,
  } as CSSProperties
  return (
    <div className={dark ? "console-root console-root-dark" : "console-root"} style={variables}>
      {children}
    </div>
  )
}

/**
 * The theme around every page of the console.
 *
 * The library is told to write two Chinese characters on a button as they are written: it
 * otherwise sets a space between them, which would change the name a screen reader, and a test,
 * meets.
 */
export function ConsoleThemeProvider({ children }: { children: ReactElement }): ReactElement {
  const dark = useDarkScheme()
  return (
    <ConfigProvider
      locale={zhCN}
      theme={{
        ...consoleTheme(dark),
        algorithm: dark ? theme.darkAlgorithm : theme.defaultAlgorithm,
      }}
      button={{ autoInsertSpace: false }}
    >
      <AntApp>
        {/* The scheme is asked once, here; the root that carries the variables takes it as a prop. */}
        <ThemeRoot dark={dark}>{children}</ThemeRoot>
      </AntApp>
    </ConfigProvider>
  )
}
