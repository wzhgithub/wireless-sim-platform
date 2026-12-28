/**
 * The shell every signed-in page renders inside: a side panel with the console's name and its
 * pages in groups (the administrator's pages for an administrator alone), which folds to its icons
 * and, on a narrow window, draws over the page; a bar with the way to the page and the page's name,
 * the words things are labelled with, the scheme the page is drawn in, and the way out; and the
 * page itself, as wide as the window where a page draws a scene.
 *
 * The shell also keeps what the twin's pages share: the vocabulary in use — chosen in the bar, and
 * the same choice for every page — and the notices a page shows. A twin page that brings its own
 * providers gives way to these, so one choice of words holds everywhere.
 *
 * Until the session knows who is signed in, the shell says so; while the gateway cannot be reached
 * it shows the unreachable notice instead of any page; a visitor nobody can name is sent to the
 * sign-in form. On paper the shell is left out and the page alone is printed, by the print rules
 * of `index.css`, which know the shell by the names `console-` it gives its parts.
 */

import {
  Boxes,
  ChevronRight,
  ClipboardList,
  Database,
  FlaskConical,
  KeyRound,
  LogOut,
  Monitor,
  Moon,
  Orbit,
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
import { useRef, useState } from "react"
import { Link, Navigate, NavLink, Outlet, useLocation } from "react-router-dom"
import { CONSOLE_PAGES } from "../pages/registry"
import { useSession } from "../session/SessionContext"
import type { SignedInUser } from "../api/gatewayClient"
import { TerminologyProvider } from "../twin/terminology/TerminologyProvider"
import { TerminologySwitcher } from "../twin/terminology/TerminologySwitcher"
import { ToastProvider } from "../twin/shared/ToastStack"
import { TWIN_WORKSPACE_PATH } from "../twin/workspace/workspaceRoutes"
import { CONSTELLATION_VIEW_PATH } from "../twin/constellation/ConstellationPage"
import { ConsoleBarContext } from "./consoleBar"
import type { ConsoleBar } from "./consoleBar"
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
  [TWIN_WORKSPACE_PATH]: <Boxes />,
  [CONSTELLATION_VIEW_PATH]: <Orbit />,
}

/** The pages in the order and the groups the side panel lists them: the simulation, and the platform. */
const GROUPS: readonly { readonly label: string; readonly paths: readonly string[] }[] = [
  // The Digital Twin is one workspace (ADR-0014): the simulation is the first thing the side panel
  // offers, and the console opens on it.
  { label: "仿真", paths: [TWIN_WORKSPACE_PATH, CONSTELLATION_VIEW_PATH] },
  { label: "平台", paths: ["/scenarios", "/experiments", "/jobs", "/measured-data", "/host", "/access-tokens", "/users", "/audit"] },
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
  // A page of a section — a twin page under the twin, a job's page under the jobs — is named after
  // its section; the section's own page is the section.
  if (page === undefined || page.path === `/${section}`) {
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

/**
 * How the vocabulary is offered in the bar above the page: on one line, its name beside the
 * choice, on a single line of its own and in the bar's quiet tone, taking only the room its
 * longest name needs. On a window too narrow for both, the name is kept for a screen reader alone
 * and the choice is narrowed.
 */
const VOCABULARY_IN_THE_BAR =
  "w-28 shrink-0 flex-row items-center gap-2 sm:w-auto [&>label]:whitespace-nowrap [&>label]:font-normal [&>label]:text-muted-foreground max-sm:[&>label]:sr-only"

export function ConsoleLayout(): ReactElement {
  const { user, resolving, unreachable, retry } = useSession()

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
  return (
    <TerminologyProvider>
      <ToastProvider>
        <SignedInConsole user={user} />
      </ToastProvider>
    </TerminologyProvider>
  )
}

/** The shell around the page of a user who is signed in: the panel, the bar and the page. */
function SignedInConsole({ user }: { readonly user: SignedInUser }): ReactElement {
  const { signOut } = useSession()
  const location = useLocation()
  const [folded, setFolded] = useState(false)
  const [drawn, setDrawn] = useState(false)
  // The place a page may claim in the bar, in the place of the way to the page, for lines of its
  // own: the Twin Workspace draws its lines there while it is the page on screen. A page that
  // draws nothing there leaves the way to the page standing.
  const slot = useRef<HTMLDivElement | null>(null)
  const [claimed, setClaimed] = useState(false)
  const bar: ConsoleBar = { present: true, slot, claim: setClaimed }

  const open = (path: string): boolean => CONSOLE_PAGES.some(
    (page) => page.path === path && page.inNavigation && (!page.adminOnly || user.is_admin),
  )
  const groups = GROUPS.map((group) => ({ ...group, paths: group.paths.filter(open) })).filter(
    (group) => group.paths.length > 0,
  )
  const trail = trailOf(location.pathname)
  const initial = user.username.trim().charAt(0).toUpperCase() || "?"

  return (
    <ConsoleBarContext.Provider value={bar}>
    {/* A page that draws a scene — the Twin Workspace — is one screen the height of the window, and
        nothing of it scrolls but its own parts. Under 760 pixels the workspace stacks its scene
        above its panels and grows taller than the window, so the two rules that would hold the root
        to the window and clip the rest hold from 760 pixels up alone: below that the document
        itself scrolls the whole stack to the panels, by the wheel, by a key or by a touch. */}
    <div className="flex min-h-svh bg-background min-[760px]:has-[.twin-workspace]:h-svh min-[760px]:has-[.twin-workspace]:overflow-hidden">
      {/* A narrow window: the panel draws over the page, and this veil closes it. */}
      {drawn && (
        <div
          aria-hidden="true"
          className="console-veil fixed inset-0 z-30 bg-foreground/45 backdrop-blur-[2px] md:hidden"
          onClick={() => setDrawn(false)}
        />
      )}
      <aside
        aria-label="控制台"
        className={cn(
          "console-sidebar fixed inset-y-0 left-0 z-40 flex h-dvh w-[232px] shrink-0 flex-col border-r border-sidebar-border bg-sidebar transition-[width,transform] duration-200 ease-out md:sticky md:top-0 md:translate-x-0",
          drawn ? "translate-x-0" : "-translate-x-full",
          folded && "md:w-[60px]",
        )}
      >
        <div className={cn("flex h-14 shrink-0 items-center gap-2.5 border-b border-sidebar-border px-3", folded && "md:justify-center md:px-0")}>
          <Link to="/" className={cn("flex min-w-0 items-center gap-3 rounded-control", folded && "md:px-1")} title="无线仿真控制台">
            {/* The console's mark: a tile in the accent's gradient, as the reference pages draw one. */}
            <span
              aria-hidden="true"
              className="flex size-9 shrink-0 items-center justify-center rounded-mark bg-[image:var(--brand-gradient)] text-white shadow-mark [&_svg]:size-5"
            >
              <Radar />
            </span>
            <span className={cn("truncate text-h3 leading-none font-heading text-foreground", folded && "md:sr-only")}>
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
                  "px-2.5 pb-1.5 text-xs leading-4 font-medium tracking-wide text-muted-foreground",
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
                  // The page on screen carries the mark of the page. Where the way to another page
                  // leads through this one — the twin, on one of its pages; the jobs, on one
                  // job — this page is only named, as the way there. (A route is matched without
                  // regard to letter case, as the router matches it.)
                  const here = location.pathname.toLowerCase()
                  const onPage = here === path.toLowerCase()
                  const under = !onPage && here.startsWith(`${path.toLowerCase()}/`)
                  return (
                    <li key={path}>
                      <NavLink
                        to={path}
                        title={folded ? page.title : undefined}
                        className={cn(
                          "flex h-9 items-center gap-2.5 rounded-control px-2.5 text-sm transition-colors [&_svg]:size-4 [&_svg]:shrink-0",
                          onPage
                            ? "bg-sidebar-accent font-semibold text-sidebar-accent-foreground [&>.nav-icon]:text-blue"
                            : under
                              ? "text-sidebar-accent-foreground hover:bg-sidebar-accent/60"
                              : "text-sidebar-foreground hover:bg-sidebar-accent/60 hover:text-sidebar-accent-foreground",
                          folded && "md:justify-center md:px-0",
                        )}
                        aria-current={onPage ? "page" : under ? "true" : undefined}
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
            className="flex size-9 shrink-0 items-center justify-center rounded-tile bg-blue-soft text-sm font-bold text-blue-text"
          >
            {initial}
          </span>
          <div className={cn("flex min-w-0 flex-col", folded && "md:sr-only")}>
            <span className="signed-in-user truncate text-sm leading-4 font-semibold text-foreground" title={`已登录：${user.username}`}>
              {user.username}
            </span>
            <span className="text-xs leading-4 text-muted-foreground">{user.is_admin ? "管理员" : "用户"}</span>
          </div>
        </div>
      </aside>

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="console-topbar sticky top-0 z-20 flex min-h-14 shrink-0 items-center gap-1.5 border-b border-border bg-card/85 px-3 backdrop-blur-md sm:px-4">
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
          {/* The place a page may draw its lines into, before the way to the page; a page that has
              drawn there leaves the way hidden, as its lines stand in its place. */}
          <div ref={slot} hidden={!claimed} className="flex min-w-0 flex-1 flex-col gap-0.5 py-1.5" />
          {!claimed && (
          <nav aria-label="所在位置" className="flex min-w-0 items-center gap-1.5 text-sm">
            {trail.map((name, index) => (
              <span key={name} className="flex min-w-0 items-center gap-1.5">
                {index > 0 && <ChevronRight aria-hidden="true" className="size-3.5 shrink-0 text-muted-foreground/60" />}
                <span
                  className={cn(
                    "truncate",
                    index === trail.length - 1 ? "font-semibold text-foreground" : "text-muted-foreground",
                  )}
                >
                  {name}
                </span>
              </span>
            ))}
          </nav>
          )}
          <div className="ml-auto flex shrink-0 items-center gap-1">
            <TerminologySwitcher className={VOCABULARY_IN_THE_BAR} />
            <SchemeSwitch />
            {/* On a narrow window the way out shows its icon alone, so that the way to the page
                keeps its room beside the vocabulary; its name stays for whoever does not see. */}
            <Button
              variant="ghost"
              size="sm"
              icon={<LogOut />}
              aria-label="退出登录"
              className="text-muted-foreground"
              onClick={() => void signOut()}
            >
              <span className="max-sm:sr-only">退出登录</span>
            </Button>
          </div>
        </header>
        {/* A management page keeps to a measure a table and two short blocks beside each other read
            well across — as wide as the window up to that measure, and no further; a page that draws
            a scene — the scenario editor with its canvas, a twin page with its view of the place, a
            twin subpage — is as wide as the window, which it tells by the class its own root
            carries. */}
        <main className="console-main mx-auto flex w-full max-w-[1600px] min-h-0 flex-1 flex-col gap-6 px-4 py-6 sm:px-6 lg:px-8 has-[.scenario-editor]:max-w-none has-[.twin-workspace]:max-w-none has-[.twin-workspace]:gap-0 has-[.twin-workspace]:p-0">
          <Outlet />
        </main>
      </div>
    </div>
    </ConsoleBarContext.Provider>
  )
}
