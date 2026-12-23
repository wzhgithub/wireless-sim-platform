/**
 * The shell every signed-in page renders inside: the console's name, the
 * navigation across its pages (the administrator's pages for an administrator
 * alone), the signed-in user's name, and the way out.
 *
 * Until the session knows who is signed in, the shell says so; while the
 * gateway cannot be reached it shows the unreachable notice instead of any
 * page; a visitor nobody can name is sent to the sign-in form.
 */

import type { ReactElement } from "react"
import { Link, Navigate, NavLink, Outlet } from "react-router-dom"
import { CONSOLE_PAGES } from "../pages/registry"
import { useSession } from "../session/SessionContext"
import { GatewayUnreachable } from "./GatewayUnreachable"

export function ConsoleLayout(): ReactElement {
  const { user, resolving, unreachable, retry, signOut } = useSession()

  if (resolving) {
    return (
      <main className="connecting">
        <p role="status">正在连接网关…</p>
      </main>
    )
  }
  if (unreachable) {
    return <GatewayUnreachable onRetry={() => void retry()} />
  }
  if (user === null) {
    return <Navigate to="/login" replace />
  }

  return (
    <div className="console">
      <header className="console-header">
        <Link to="/" className="brand">
          无线仿真控制台
        </Link>
        <nav aria-label="控制台页面">
          {CONSOLE_PAGES.filter(
            (page) => page.inNavigation && (!page.adminOnly || user.is_admin),
          ).map((page) => (
            <NavLink
              key={page.path}
              to={page.path}
              className={({ isActive }) => (isActive ? "nav-link is-active" : "nav-link")}
            >
              {page.title}
            </NavLink>
          ))}
        </nav>
        <span className="signed-in-user">{user.username}</span>
        <button type="button" onClick={() => void signOut()}>
          退出登录
        </button>
      </header>
      <main className="console-page">
        <Outlet />
      </main>
    </div>
  )
}
