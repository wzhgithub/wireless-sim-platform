/**
 * The console's routes and its entry point.
 *
 * {@link ConsoleRoutes} is the one place the console's pages become routes: the
 * list itself lives in `pages/registry.tsx`, and every page the registry names
 * is mounted here under its path, with the administrator's pages gated. The
 * unknown address is answered inside the layout, so the navigation stays.
 *
 * {@link App} is what the browser opens: the router around the routes and the
 * session around everything.
 */

import type { ReactElement } from "react"
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom"
import { ConsoleLayout } from "./layout/ConsoleLayout"
import { NotFoundPage } from "./pages/NotFoundPage"
import { RequireAdministrator } from "./pages/RequireAdministrator"
import { SignInPage } from "./pages/SignInPage"
import { CONSOLE_HOME_PATH, CONSOLE_PAGES } from "./pages/registry"
import type { ConsolePage } from "./pages/registry"
import { SessionProvider } from "./session/SessionContext"
import { ConsoleThemeProvider } from "./ui/theme"

function pageElement(page: ConsolePage): ReactElement {
  return page.adminOnly ? <RequireAdministrator>{page.element}</RequireAdministrator> : page.element
}

/** The routes of the console, built from the registry; rendered inside a router and a session. */
export function ConsoleRoutes(): ReactElement {
  return (
    <Routes>
      <Route path="/login" element={<SignInPage />} />
      <Route element={<ConsoleLayout />}>
        <Route index element={<Navigate to={CONSOLE_HOME_PATH} replace />} />
        {CONSOLE_PAGES.map((page) => (
          <Route key={page.path} path={page.path} element={pageElement(page)} />
        ))}
        <Route path="*" element={<NotFoundPage />} />
      </Route>
    </Routes>
  )
}

export interface AppProps {
  /** Replaces the browser's fetch — the stand-in for the network in tests. */
  readonly fetch?: typeof fetch
}

/** The console as the browser opens it: the theme around the router, the session around the pages. */
export function App({ fetch: fetchImpl }: AppProps): ReactElement {
  return (
    <ConsoleThemeProvider>
      <BrowserRouter>
        <SessionProvider fetch={fetchImpl}>
          <ConsoleRoutes />
        </SessionProvider>
      </BrowserRouter>
    </ConsoleThemeProvider>
  )
}
