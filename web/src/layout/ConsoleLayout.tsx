/**
 * The shell every signed-in page renders inside: a side panel with the console's name and its
 * pages in groups (the administrator's pages for an administrator alone), which folds to its icons
 * and, on a narrow window, draws over the page; a bar with the way to the page and the page's name,
 * the scheme the page is drawn in, and the way out; and the page itself.
 *
 * Until the session knows who is signed in, the shell says so; while the gateway cannot be reached
 * it shows the unreachable notice instead of any page; a visitor nobody can name is sent to the
 * sign-in form.
 */

import {
  ChevronRight,
  ClipboardList,
  Database,
  FlaskConical,
  KeyRound,
  LogOut,
  Monitor,
  Moon,
  PanelLeft,
  Radar,
  ScrollText,
  Server,
  Sun,
  Users,
  Workflow,
  X,
} from "lucide-react"
import type { ReactElement } from "react"
import { useState } from "react"
import { Link, Navigate, NavLink, Outlet, useLocation } from "react-router-dom"
import { CONSOLE_PAGES } from "../pages/registry"
import { useSession } from "../session/SessionContext"
import { Button, Spinner } from "../ui/kit"
import { useTheme } from "../ui/theme"
import type { SchemeChoice } from "../ui/theme"
import { cn } from "../lib/utils"
import { GatewayUnreachable } from "./GatewayUnreachable"

/** The icon beside each page in the navigation, by the page's path. */
const PAGE_ICONS: Readonly<Record<string, ReactElement>> = {
  "/scenarios": <Workflow />,
  "/experiments": <FlaskConical />,
  "/jobs": <ClipboardList />,
  "/measured-data": <Database />,
  "/host": <Server />,
  "/access-tokens": <KeyRound />,
  "/audit": <ScrollText />,
  "/users": <Users />,
}

/** The pages in the order and the groups the side panel lists them. */
const GROUPS: readonly { readonly label: string; readonly paths: readonly string[] }[] = [
  { label: "工作区", paths: ["/scenarios", "/experiments", "/jobs"] },
  { label: "平台", paths: ["/measured-data", "/host", "/access-tokens"] },
  { label: "管理", paths: ["/users", "/audit"] },
]

/** The page a way leads to, in the order of the bar above the content: its section, then itself.
 * A detail way (one job, one run, one experiment) takes its section's name and its own. */
function trailOf(pathname: string): readonly string[] {
  const section = pathname.split("/")[1] ?? ""
  // A run's page is reached from a job's page, and the navigation keeps it there.
  const sectionName = section === "runs" ? "作业" : CONSOLE_PAGES.find((page) => page.path === `/${section}`)?.title
  if (sectionName === undefined) {
    return ["控制台"]
  }
  const page = CONSOLE_PAGES.find(
    (candidate) =>
      candidate.path === pathname ||
      (candidate.path.startsWith(`/${section}/`) && pathname.startsWith(candidate.path.split("/:")[0] ?? "")),
  )
  if (page === undefined || pathname === page.path) {
    return [sectionName]
  }
  return [sectionName, page.title]
}

/** What the button of the scheme shows and says for each choice, and what comes next. */
const SCHEME_STEPS: Readonly<
  Record<
    SchemeChoice,
    { readonly icon: ReactElement; readonly next: SchemeChoice; readonly says: string }
  >
> = {
  system: { icon: <Monitor />, next: "light", says: "配色跟随系统；点击改为浅色" },
  light: { icon: <Sun />, next: "dark", says: "配色为浅色；点击改为深色" },
  dark: { icon: <Moon />, next: "system", says: "配色为深色；点击改为跟随系统" },
}

/**
 * The button that changes the scheme the page is drawn in. It goes three ways round — the
 * system's setting, light, dark — so that a person who chose a scheme can come back to the
 * system's.
 */
function SchemeSwitch(): ReactElement {
  const { choice, choose } = useTheme()
  const step = SCHEME_STEPS[choice]
  return (
    <Button
      variant="ghost"
      size="icon-sm"
      aria-label={step.says}
      title={step.says}
      onClick={() => choose(step.next)}
    >
      {step.icon}
    </Button>
  )
}

export function ConsoleLayout(): ReactElement {
  const { user, resolving, unreachable, retry, signOut } = useSession()
  const location = useLocation()
  const [folded, setFolded] = useState(false)
  const [drawn, setDrawn] = useState(false)

  if (resolving) {
    return (
      <main className="flex min-h-svh items-center justify-center gap-2.5 bg-background text-sm text-muted-foreground">
        <Spinner />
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

  const open = (path: string): boolean => CONSOLE_PAGES.some(
    (page) => page.path === path && page.inNavigation && (!page.adminOnly || user.is_admin),
  )
  const groups = GROUPS.map((group) => ({ ...group, paths: group.paths.filter(open) })).filter(
    (group) => group.paths.length > 0,
  )
  const trail = trailOf(location.pathname)
  const initial = user.username.trim().charAt(0).toUpperCase() || "?"

  return (
    <div className="flex min-h-svh bg-background">
      {/* A narrow window: the panel draws over the page, and this veil closes it. */}
      {drawn && (
        <div
          aria-hidden="true"
          className="fixed inset-0 z-30 bg-zinc-950/40 backdrop-blur-[2px] md:hidden"
          onClick={() => setDrawn(false)}
        />
      )}
      <aside
        aria-label="控制台"
        className={cn(
          "fixed inset-y-0 left-0 z-40 flex h-dvh w-[232px] shrink-0 flex-col border-r border-sidebar-border bg-sidebar transition-[width,transform] duration-200 ease-out md:sticky md:top-0 md:translate-x-0",
          drawn ? "translate-x-0" : "-translate-x-full",
          folded && "md:w-[60px]",
        )}
      >
        <div className={cn("flex h-14 shrink-0 items-center gap-2.5 border-b border-sidebar-border px-3", folded && "md:justify-center md:px-0")}>
          <Link to="/" className={cn("flex min-w-0 items-center gap-2.5 rounded-md", folded && "md:px-1")} title="无线仿真控制台">
            <span
              aria-hidden="true"
              className="flex size-8 shrink-0 items-center justify-center rounded-lg bg-indigo-600 text-white [&_svg]:size-[18px]"
            >
              <Radar />
            </span>
            <span className={cn("truncate text-[15px] leading-none font-semibold tracking-tight text-foreground", folded && "md:sr-only")}>
              无线仿真控制台
            </span>
          </Link>
          <Button
            variant="ghost"
            size="icon-sm"
            aria-label="关闭导航"
            className="ml-auto text-muted-foreground md:hidden"
            onClick={() => setDrawn(false)}
          >
            <X />
          </Button>
        </div>

        <nav id="console-nav" aria-label="控制台页面" className="flex-1 overflow-y-auto px-2 py-3">
          {groups.map((group) => (
            <div key={group.label} className="mb-4 last:mb-0">
              <p
                className={cn(
                  "px-2.5 pb-1.5 text-[11px] leading-4 font-semibold tracking-wider text-muted-foreground",
                  folded && "md:hidden",
                )}
              >
                {group.label}
              </p>
              <ul className="flex flex-col gap-0.5">
                {group.paths.map((path) => {
                  const page = CONSOLE_PAGES.find((candidate) => candidate.path === path)
                  if (page === undefined) {
                    return null
                  }
                  return (
                    <li key={path}>
                      <NavLink
                        to={path}
                        title={folded ? page.title : undefined}
                        className={({ isActive }) =>
                          cn(
                            "flex h-9 items-center gap-2.5 rounded-lg px-2.5 text-sm transition-colors [&_svg]:size-4 [&_svg]:shrink-0",
                            isActive
                              ? "bg-sidebar-accent font-medium text-sidebar-accent-foreground"
                              : "text-sidebar-foreground hover:bg-sidebar-accent/60 hover:text-sidebar-accent-foreground",
                            folded && "md:justify-center md:px-0",
                          )
                        }
                        onClick={() => setDrawn(false)}
                      >
                        {PAGE_ICONS[path] !== undefined && (
                          <span className="nav-icon flex shrink-0 items-center" aria-hidden="true">
                            {PAGE_ICONS[path]}
                          </span>
                        )}
                        <span className={cn("nav-label truncate", folded && "md:sr-only")}>{page.title}</span>
                      </NavLink>
                    </li>
                  )
                })}
              </ul>
            </div>
          ))}
        </nav>

        <div
          className={cn(
            "flex shrink-0 items-center gap-2.5 border-t border-sidebar-border p-3",
            folded && "md:justify-center md:p-2",
          )}
        >
          <span
            aria-hidden="true"
            className="flex size-8 shrink-0 items-center justify-center rounded-full bg-indigo-500/10 text-xs font-semibold text-indigo-600 ring-1 ring-indigo-500/25 ring-inset dark:text-indigo-300"
          >
            {initial}
          </span>
          <div className={cn("flex min-w-0 flex-col", folded && "md:sr-only")}>
            <span className="signed-in-user truncate text-sm leading-4 font-medium text-foreground" title={`已登录：${user.username}`}>
              {user.username}
            </span>
            <span className="text-xs leading-4 text-muted-foreground">{user.is_admin ? "管理员" : "用户"}</span>
          </div>
        </div>
      </aside>

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="sticky top-0 z-20 flex h-14 shrink-0 items-center gap-1.5 border-b border-border bg-background/80 px-3 backdrop-blur-md sm:px-4">
          {/* A wide window: the panel stands beside the page and folds to its icons. A narrow
              one: it is out of the way and draws over the page. Two buttons, each for its
              window, so that the two states never answer for each other. */}
          <Button
            variant="ghost"
            size="icon-sm"
            aria-label={folded ? "展开导航" : "收起导航"}
            aria-expanded={folded ? "false" : "true"}
            aria-controls="console-nav"
            className="text-muted-foreground hidden md:inline-flex"
            onClick={() => setFolded((previous) => !previous)}
          >
            <PanelLeft />
          </Button>
          <Button
            variant="ghost"
            size="icon-sm"
            aria-label={drawn ? "收起导航" : "展开导航"}
            aria-expanded={drawn ? "true" : "false"}
            aria-controls="console-nav"
            className="text-muted-foreground md:hidden"
            onClick={() => setDrawn((previous) => !previous)}
          >
            <PanelLeft />
          </Button>
          <nav aria-label="所在位置" className="flex min-w-0 items-center gap-1.5 text-sm">
            {trail.map((name, index) => (
              <span key={name} className="flex min-w-0 items-center gap-1.5">
                {index > 0 && <ChevronRight aria-hidden="true" className="size-3.5 shrink-0 text-muted-foreground/60" />}
                <span
                  className={cn(
                    "truncate",
                    index === trail.length - 1 ? "font-medium text-foreground" : "text-muted-foreground",
                  )}
                >
                  {name}
                </span>
              </span>
            ))}
          </nav>
          <div className="ml-auto flex items-center gap-1">
            <SchemeSwitch />
            <Button variant="ghost" size="sm" icon={<LogOut />} className="text-muted-foreground" onClick={() => void signOut()}>
              退出登录
            </Button>
          </div>
        </header>
        <main className="mx-auto flex w-full max-w-[1280px] flex-1 flex-col gap-6 px-4 py-6 sm:px-6 lg:px-8 has-[.scenario-editor]:max-w-none">
          <Outlet />
        </main>
      </div>
    </div>
  )
}
