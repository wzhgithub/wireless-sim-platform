/**
 * The shell every signed-in page renders inside: the console's name, a side panel with the
 * navigation across its pages (the administrator's pages for an administrator alone) that folds
 * to its icons, the signed-in user's name, and the way out.
 *
 * Until the session knows who is signed in, the shell says so; while the gateway cannot be
 * reached it shows the unreachable notice instead of any page; a visitor nobody can name is sent
 * to the sign-in form.
 */

import { useState } from "react"
import type { ReactElement } from "react"
import { Link, Navigate, NavLink, Outlet } from "react-router-dom"
import {
  AuditOutlined,
  ClusterOutlined,
  DatabaseOutlined,
  DesktopOutlined,
  ExperimentOutlined,
  KeyOutlined,
  MenuFoldOutlined,
  MenuUnfoldOutlined,
  RadarChartOutlined,
  ScheduleOutlined,
  TeamOutlined,
} from "@ant-design/icons"
import { Spin } from "antd"
import { Button } from "../ui/kit"
import { CONSOLE_PAGES } from "../pages/registry"
import { useSession } from "../session/SessionContext"
import { GatewayUnreachable } from "./GatewayUnreachable"

/** The icon beside each page in the navigation, by the page's path. */
const PAGE_ICONS: Readonly<Record<string, ReactElement>> = {
  "/scenarios": <ClusterOutlined />,
  "/experiments": <ExperimentOutlined />,
  "/jobs": <ScheduleOutlined />,
  "/measured-data": <DatabaseOutlined />,
  "/host": <DesktopOutlined />,
  "/audit": <AuditOutlined />,
  "/users": <TeamOutlined />,
  "/access-tokens": <KeyOutlined />,
}

export function ConsoleLayout(): ReactElement {
  const { user, resolving, unreachable, retry, signOut } = useSession()
  const [folded, setFolded] = useState(false)

  if (resolving) {
    return (
      <main className="connecting">
        <Spin size="small" />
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

  const pages = CONSOLE_PAGES.filter(
    (page) => page.inNavigation && (!page.adminOnly || user.is_admin),
  )
  return (
    <div className="console-shell">
      <aside className={folded ? "console-sider is-collapsed" : "console-sider"}>
        <Link to="/" className="console-brand">
          <span className="console-mark" aria-hidden="true">
            <RadarChartOutlined />
          </span>
          <span className={folded ? "console-brand-name visually-hidden" : "console-brand-name"}>
            无线仿真控制台
          </span>
        </Link>
        <nav id="console-nav" aria-label="控制台页面" className="console-nav">
          {pages.map((page) => (
            <NavLink
              key={page.path}
              to={page.path}
              title={folded ? page.title : undefined}
              className={({ isActive }) => (isActive ? "nav-link is-active" : "nav-link")}
            >
              {PAGE_ICONS[page.path] !== undefined && (
                <span className="nav-icon" aria-hidden="true">
                  {PAGE_ICONS[page.path]}
                </span>
              )}
              <span className={folded ? "nav-label visually-hidden" : "nav-label"}>{page.title}</span>
            </NavLink>
          ))}
        </nav>
        <button
          type="button"
          className="sider-toggle"
          aria-label={folded ? "展开导航" : "收起导航"}
          aria-expanded={folded ? "false" : "true"}
          aria-controls="console-nav"
          onClick={() => setFolded((previous) => !previous)}
        >
          {folded ? <MenuUnfoldOutlined /> : <MenuFoldOutlined />}
        </button>
      </aside>
      <div className="console-main">
        <header className="console-header">
          <span className="signed-in-user" title={`已登录：${user.username}`}>
            {user.username}
          </span>
          <Button onClick={() => void signOut()}>退出登录</Button>
        </header>
        <main className="console-page">
          <Outlet />
        </main>
      </div>
    </div>
  )
}
