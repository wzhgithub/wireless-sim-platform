/**
 * The console's pages and their routes, in the order the navigation shows them.
 *
 * A later stage adds a page by adding one entry here — the navigation and the
 * routes both follow the list — and replaces a placeholder by giving the entry
 * its real element. `adminOnly` keeps a page out of an ordinary user's
 * navigation and shows a plain notice instead of its content if it is opened
 * anyway.
 */

import type { ReactElement } from "react"
import { PlaceholderPage } from "./PlaceholderPage"

export interface ConsolePage {
  /** The route path under the console; also the address the navigation links to. */
  readonly path: string
  /** The page's name as the user sees it. */
  readonly title: string
  /** Only an administrator may open the page. */
  readonly adminOnly: boolean
  /** What the route renders; a placeholder until the page's stage replaces it. */
  readonly element: ReactElement
}

export const CONSOLE_PAGES: readonly ConsolePage[] = [
  { path: "/scenarios", title: "场景", adminOnly: false, element: <PlaceholderPage title="场景" /> },
  { path: "/experiments", title: "试验", adminOnly: false, element: <PlaceholderPage title="试验" /> },
  { path: "/jobs", title: "作业", adminOnly: false, element: <PlaceholderPage title="作业" /> },
  { path: "/measured-data", title: "实测数据", adminOnly: false, element: <PlaceholderPage title="实测数据" /> },
  { path: "/host", title: "计算主机", adminOnly: false, element: <PlaceholderPage title="计算主机" /> },
  { path: "/audit", title: "审计记录", adminOnly: true, element: <PlaceholderPage title="审计记录" /> },
  { path: "/users", title: "用户", adminOnly: true, element: <PlaceholderPage title="用户" /> },
]

/** Where the console opens: its first page. */
export const CONSOLE_HOME_PATH = CONSOLE_PAGES[0]?.path ?? "/"
