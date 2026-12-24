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

/** The side panel's colour: a deep blue in either scheme, as the console's own mark. */
export const SIDER_BACKGROUND = "#0d1a3a"

/** The console's colours and measures, on top of what the scheme's own algorithm derives. */
function consoleTheme(dark: boolean): ThemeConfig {
  return {
    token: {
      colorPrimary: "#2563eb",
      colorInfo: "#2563eb",
      borderRadius: 8,
      colorBgLayout: dark ? "#0f1115" : "#f3f5fa",
    },
    components: {
      Layout: { siderBg: SIDER_BACKGROUND },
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
function ThemeRoot({ children }: { children: ReactElement }): ReactElement {
  const { token } = theme.useToken()
  const dark = useDarkScheme()
  const variables = {
    "--c-accent": token.colorPrimary,
    // A link's colour has to read on the scheme's own ground: the primary colour is a step too
    // dark on the dark one, where its hover colour is the lighter step.
    "--c-link": dark ? token.colorPrimaryHover : token.colorPrimary,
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
    "--c-warning": token.colorWarning,
    "--c-error": token.colorError,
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
        <ThemeRoot>{children}</ThemeRoot>
      </AntApp>
    </ConfigProvider>
  )
}
